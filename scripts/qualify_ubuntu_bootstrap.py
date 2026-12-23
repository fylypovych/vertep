#!/usr/bin/env python3
"""Disposable Ubuntu 24.04 bootstrap lifecycle evidence for Issue #388 B3.

Run as root on a throwaway Ubuntu 24.04 host (the CI runner).  The harness runs the
checked-out ``bootstrap.sh`` for real: it installs the pinned container runtime,
resolves and verifies the latest *published* signed release, and starts its
containers.  It then proves, against the running appliance:

* every container is running/healthy;
* a TLS handshake on :8443 presents exactly the installed certificate, and
  ``/api/health`` answers over that HTTPS connection;
* a certificate renewal through the certificate manager is picked up by the proxy
  reload without restarting it;
* data written to PostgreSQL and storage, the generated credentials and the
  renewed certificate survive a second bootstrap run, after which HTTPS and
  health still work;
* (#391 B3) a bootstrap run of another published release that fails after
  activation is rolled back by bootstrap itself through ``vertep rollback``: the
  previous release is active and healthy again with data, credentials and the
  certificate unchanged, and a following normal bootstrap run succeeds.

The installed version is the latest published release; before the certificate renewal
its core-image services are switched to a core image built from this checkout, so the
renewal qualifies this SHA. The evidence records both.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL_ROOT = Path(os.getenv("VERTEP_INSTALL_ROOT", "/opt/vertep"))
SECRET_KEY = re.compile(r"(PASSWORD|SECRET|_KEY|TOKEN)")
MARKER = f"bootstrap-lifecycle-{os.getpid()}"
# Below the CI job limit (60 min), so the evidence is still written and uploaded.
BOOTSTRAP_TIMEOUT_SECONDS = 2700
RETIRED_SERVICES = frozenset({"dispatcher", "scheduler"})


def run(*command: str, check: bool = True, timeout: int = 3600, **kwargs) -> subprocess.CompletedProcess:
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, **kwargs)
    if check and result.returncode:
        raise RuntimeError(f"{command[0]} failed ({result.returncode}): "
                           f"{(result.stdout + result.stderr)[-3000:]}")
    return result


def env_values() -> dict[str, str]:
    values = {}
    for line in (INSTALL_ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key] = value
    return values


def compose(*arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    return run("docker", "compose", "--env-file", str(INSTALL_ROOT / ".env"),
               "-f", str(INSTALL_ROOT / "docker-compose.yml"), *arguments, check=check)


def bootstrap(log: Path, overrides: dict[str, str] | None = None, *, expect_failure: bool = False,
              on_line=None) -> dict:
    environment = {**os.environ, "VERTEP_WEB_DOMAIN": "vertep.ci",
                   "DEBIAN_FRONTEND": "noninteractive", **(overrides or {})}
    # bootstrap refuses to interrupt the watchdog, which a rollback or restart may have just woken.
    run("systemctl", "stop", "vertep-watchdog.timer", check=False)
    wait(lambda: run("systemctl", "show", "-p", "ActiveState", "--value", "vertep-watchdog.service",
                     check=False).stdout.strip() not in {"active", "activating", "deactivating"},
         300, "the watchdog run to finish")
    started = time.monotonic()
    # Written line by line with the time: a stalled run must still leave evidence of where it stalled.
    process = subprocess.Popen(["bash", str(ROOT / "bootstrap.sh")], cwd=ROOT, env=environment,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, errors="replace", start_new_session=True)
    timer = threading.Timer(BOOTSTRAP_TIMEOUT_SECONDS, os.killpg, (process.pid, signal.SIGKILL))
    timer.start()
    try:
        with log.open("w", encoding="utf-8") as sink:
            for line in process.stdout:
                safe = re.sub(r"(?<=token=)[^\s&]+", "[redacted]", line)
                safe = re.sub(r"(Setup code \(if needed\): )\S+", r"\1[redacted]", safe)
                stamped = f"{time.strftime('%H:%M:%S')} {safe}"
                sink.write(stamped)
                sink.flush()
                if line.startswith("==>"):
                    print(stamped, end="", flush=True)
                if on_line:
                    on_line(line)
        returncode = process.wait()
    finally:
        timed_out = not timer.is_alive()
        timer.cancel()
    output = log.read_text(encoding="utf-8")
    if timed_out:
        raise RuntimeError(f"bootstrap exceeded {BOOTSTRAP_TIMEOUT_SECONDS}s: {output[-3000:]}")
    if bool(returncode) != expect_failure:
        raise RuntimeError(f"bootstrap {'unexpectedly succeeded' if expect_failure else 'failed'} "
                           f"({returncode}): {output[-3000:]}")
    return {"seconds": round(time.monotonic() - started), "log": str(log),
            "returncode": returncode, "output_tail": output[-2000:]}


def active_release() -> str:
    return os.path.basename(os.readlink(INSTALL_ROOT / "current"))


def adopt_release_layout() -> dict:
    """Move a fresh flat bootstrap install into the immutable ``releases/`` layout.

    Same steps as the legacy migration in ``vertep apply-update`` (installed
    ``scripts/release-layout.py`` prepare + activate of the installed version), so
    bootstrap's snapshot/activation/rollback path is reachable.  #394 B3.
    """
    if (INSTALL_ROOT / "current").is_symlink():
        return {"migrated": False, "release": active_release()}
    with tempfile.TemporaryDirectory(prefix="vertep-legacy-release.") as staging:
        run("bash", "-c", "tar --exclude=.git --exclude=./backups --exclude=./runtime "
            "--exclude=./releases --exclude=./current --exclude=./models --exclude=./storage "
            "--exclude=./data --exclude=./logs --exclude='*.pyc' -cf - -C \"$1\" . "
            "| tar -xf - -C \"$2\"", "_", str(INSTALL_ROOT), staging)
        catalog = INSTALL_ROOT / "runtime" / "deployment-services.json"
        if catalog.is_file():
            (Path(staging) / "runtime").mkdir()
            shutil.copy2(catalog, Path(staging) / "runtime" / catalog.name)
        version = (Path(staging) / "VERSION").read_text(encoding="utf-8").strip()
        layout = str(INSTALL_ROOT / "scripts" / "release-layout.py")
        run("python3", layout, "prepare", str(INSTALL_ROOT), f"{staging}::{version}")
        run("python3", layout, "activate", str(INSTALL_ROOT), version)
    assert active_release() == version
    return {"migrated": True, "release": version}


def containers() -> list[dict]:
    root = INSTALL_ROOT / "current" if (INSTALL_ROOT / "current").is_symlink() else INSTALL_ROOT
    rows = run("docker", "compose", "--env-file", str(INSTALL_ROOT / ".env"), "-f",
               str(root / "docker-compose.yml"), "ps", "--all", "--format", "json").stdout.strip()
    parsed = [json.loads(line) for line in rows.splitlines() if line.strip().startswith("{")]
    if not parsed and rows.startswith("["):
        parsed = json.loads(rows)
    return [{"service": row.get("Service"), "state": row.get("State"), "health": row.get("Health"),
             "image": row.get("Image")} for row in parsed]


def containers_ready(rows: list[dict], *, expected=None) -> bool:
    serving = [row for row in rows if row["service"] != "migrate"
               and (expected is None or row["service"] in expected)]
    if expected is not None and {row["service"] for row in serving} != set(expected) - {"migrate"}:
        return False
    return bool(serving) and all(row["state"] == "running" and row["health"] in ("", "healthy", None)
                                 for row in serving)


def certificate_sha256() -> str:
    pem = (INSTALL_ROOT / "tls" / "vertep.crt").read_text(encoding="ascii")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def handshake() -> dict:
    """TLS handshake verified against the installed certificate, plus /api/health."""
    context = ssl.create_default_context(cafile=str(INSTALL_ROOT / "tls" / "vertep.crt"))
    context.check_hostname = False  # the chain is verified; the fingerprint is compared below
    with socket.create_connection(("127.0.0.1", 8443), timeout=15) as raw:
        with context.wrap_socket(raw, server_hostname="vertep.ci") as tls:
            presented = hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()
            tls.sendall(b"GET /api/health HTTP/1.1\r\nHost: vertep.ci\r\nConnection: close\r\n\r\n")
            response = b""
            while chunk := tls.recv(65536):
                response += chunk
            version = tls.version()
    status_line = response.split(b"\r\n", 1)[0].decode("ascii", "replace")
    return {"presented_sha256": presented, "tls_version": version, "health_status_line": status_line}


def wait(predicate, timeout: float, what: str):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except (OSError, RuntimeError, ssl.SSLError) as error:
            last = error
        time.sleep(3)
    raise RuntimeError(f"timed out waiting for {what}: {last}")


def secret_fingerprints() -> dict[str, str]:
    return {key: hashlib.sha256(value.encode()).hexdigest()[:16]
            for key, value in env_values().items()
            if SECRET_KEY.search(key) and "SETUP" not in key and value}


def write_markers() -> None:
    compose("exec", "-T", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-U", "vertep", "-d", "vertep", "-c",
            f"CREATE TABLE IF NOT EXISTS ci_bootstrap_marker(value text); "
            f"INSERT INTO ci_bootstrap_marker VALUES ('{MARKER}');")
    (INSTALL_ROOT / "storage" / "ci-bootstrap-marker.txt").write_text(MARKER, encoding="utf-8")


def markers_present() -> dict:
    rows = compose("exec", "-T", "postgres", "psql", "-U", "vertep", "-d", "vertep", "-Atc",
                   f"SELECT count(*) FROM ci_bootstrap_marker WHERE value='{MARKER}'").stdout.strip()
    stored = INSTALL_ROOT / "storage" / "ci-bootstrap-marker.txt"
    return {"postgres_rows": int(rows or 0),
            "storage_file": stored.is_file() and stored.read_text(encoding="utf-8") == MARKER}


def renew_certificate() -> None:
    code = ("import urllib.request; urllib.request.urlopen(urllib.request.Request("
            "'http://certificate-manager:8096/certificate/renew', method='POST'), timeout=60).read()")
    compose("exec", "-T", "core", "python3", "-c", code)


CHECKOUT_CORE_IMAGE = "vertep-core:checkout"


def checkout_env(env_text: str, published_core: str) -> str:
    """Every service the release runs on the core image gets this checkout's build instead."""
    return "".join(f"{line.split('=', 1)[0]}={CHECKOUT_CORE_IMAGE}\n"
                   if "=" in line and line.split("=", 1)[1].strip() == published_core else line + "\n"
                   for line in env_text.splitlines())


def current_core_services() -> set[str]:
    """System services of this checkout (its compose also keeps no-op entries of retired ones)."""
    return set(json.loads((ROOT / "config" / "deployment-services.json").read_text(encoding="utf-8"))["core"])


def use_checkout_core_image() -> dict:
    """Run the installed release on the core image built from this checkout (owner decision
    30.11.2026): the checks below then qualify this SHA's CORE-image services (core,
    certificate-manager, ...), not only the latest published release. Other images and
    the runtime bundle stay those of the published release; a bootstrap rerun restores them."""
    values = env_values()
    # Only the services bootstrap started on the core image: a plain "up" would also start
    # every service of the role-independent compose file (GPU, worker, ...).
    # A service this checkout retired keeps the published image: its code is not in the new one.
    supported = current_core_services()
    services = sorted({row["service"] for row in containers()
                       if row["image"] == values["VERTEP_CORE_IMAGE"] and row["service"] in supported})
    assert {"core", "certificate-manager"} <= set(services), f"core image services not found: {services}"
    started = time.monotonic()
    run("docker", "build", "-q", "-t", CHECKOUT_CORE_IMAGE, "--build-arg", f"VERTEP_VERSION={values['VERTEP_VERSION']}",
        "-f", str(ROOT / "Dockerfile"), str(ROOT), timeout=1800)
    env_file = INSTALL_ROOT / ".env"
    env_file.write_text(checkout_env(env_file.read_text(encoding="utf-8"), values["VERTEP_CORE_IMAGE"]),
                        encoding="utf-8")
    compose("up", "-d", "--no-deps", *services)
    rows = wait(lambda: (r := containers()) and containers_ready(r) and r, 600, "healthy containers on the checkout core")
    switched = sorted(row["service"] for row in rows if row["image"] == CHECKOUT_CORE_IMAGE)
    assert "certificate-manager" in switched and "core" in switched, f"checkout core image not in use: {switched}"
    return {"image": CHECKOUT_CORE_IMAGE, "published_core": values["VERTEP_CORE_IMAGE"], "services": switched,
            "seconds": round(time.monotonic() - started)}


RELEASES_API = "https://api.github.com/repos/fylypovych/vertep/releases"


# 0.0.4.88 fixed bootstrap rollback for the schema-2 plan; older releases stop on jq instead.
ROLLBACK_PROBE_MIN_RELEASE = (0, 0, 4, 88)


def rollback_probe_release(installed: str) -> str | None:
    """Another published release: old ones get removed, so a fixed version stops existing.

    None when every other release predates ``ROLLBACK_PROBE_MIN_RELEASE``: the probe is skipped
    until the next runtime release exists.
    """
    configured = os.getenv("VERTEP_ROLLBACK_PROBE_RELEASE")
    if configured:
        return configured
    request = urllib.request.Request(RELEASES_API, headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"}
                                     if os.getenv("GITHUB_TOKEN") else {})
    with urllib.request.urlopen(request, timeout=30) as response:
        tags = [item["tag_name"] for item in json.load(response) if not item["draft"] and not item["prerelease"]]
    # Only Vertep runtime releases: component releases (<module>.<version>, #510) share the list.
    tags = [tag for tag in tags if re.fullmatch(r"v?\d+\.\d+\.\d+\.\d+", tag)]
    others = [tag for tag in tags if tag != installed]
    if not others:
        raise RuntimeError("no other published release to probe the rollback with")
    capable = [tag for tag in others
               if tuple(int(part) for part in tag.lstrip("v").split(".")) >= ROLLBACK_PROBE_MIN_RELEASE]
    return capable[0] if capable else None


def bootstrap_failure_rollback(evidence_dir: Path) -> dict:
    """#391 B3: a bootstrap that fails *after activation* is rolled back by bootstrap itself.

    The real ``bootstrap.sh`` is run against another published signed release
    (``rollback_probe_release``), so the snapshot is taken and the release is
    really activated (``bootstrap_mutated=true``).  The run is then failed after
    activation by an incomplete TLS node CA keypair check (``node-ca.key``
    temporarily hidden while ``node-ca.crt`` remains, leaving ``deployment-plan.json``
    and ``tls/vertep.crt`` intact for snapshot and rollback health checks).
    ``rollback_after_failure`` must call the standard ``vertep rollback``;
    afterwards the previous release is active again, healthy over HTTPS, and
    data, credentials and the certificate are unchanged.
    A following normal bootstrap run must succeed on the same installation.
    """
    layout = adopt_release_layout()
    before = {"release": active_release(), "secrets": secret_fingerprints(),
              "certificate": certificate_sha256(), "markers": markers_present()}
    probe_release = rollback_probe_release(before["release"])
    if probe_release is None:
        return {"skipped": "every other published release predates the bootstrap rollback fix"}
    assert before["release"] != probe_release, "probe release is already active"
    node_ca_key = INSTALL_ROOT / "tls" / "node-ca.key"
    node_ca_crt = INSTALL_ROOT / "tls" / "node-ca.crt"
    assert node_ca_key.is_file() and node_ca_crt.is_file(), "node CA keypair must exist before rollback probe"
    original_key = node_ca_key.read_bytes()
    original_mode = node_ca_key.stat().st_mode & 0o777 or 0o600
    def restore_key() -> None:
        if not node_ca_key.exists():
            fd = os.open(node_ca_key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(fd, original_key)
                os.fchmod(fd, original_mode)
            finally:
                os.close(fd)

    # The snapshot does not hold tls/ (bootstrap never changes an existing node CA), so the key is put
    # back as soon as the failure is reported: the rollback that follows must start CORE with it.
    def heal_on_failure(line: str) -> None:
        if "node CA certificate/key pair is incomplete" in line:
            restore_key()

    # Inject a deterministic post-activation failure without corrupting deployment-plan.json.
    try:
        node_ca_key.unlink()
        failed = bootstrap(evidence_dir / "bootstrap-failure.log", {
            "VERTEP_DOWNLOAD_ORIGIN": f"{RELEASES_API}/tags/{probe_release}",
            "VERTEP_ALLOW_DOWNGRADE": "1"}, expect_failure=True, on_line=heal_on_failure)
    finally:
        restore_key()
    log = Path(failed["log"]).read_text(encoding="utf-8")
    preflight = {
        "probe_release": probe_release,
        "snapshot_taken": "Backing up the installed system" in log,
        "activated_probe_release": (INSTALL_ROOT / "releases" / probe_release).is_dir(),
        "failed_after_activation": "existing node CA certificate/key pair is incomplete" in log,
        "rollback_started": "restoring the previous release" in log,
        "rollback_failed": "automatic rollback failed" in log,
    }
    restored = wait(lambda: (v := handshake()) and " 200 " in v["health_status_line"] + " " and v,
                    300, "HTTPS health after the bootstrap rollback")
    rows = wait(lambda: (r := containers()) and containers_ready(r) and r, 300,
                "healthy containers after the bootstrap rollback")
    after = {"release": active_release(), "secrets": secret_fingerprints(),
             "certificate": certificate_sha256(), "markers": markers_present()}
    result = {
        "release_layout": layout, "preflight": preflight, "failed_run": failed,
        "release_before": before["release"], "release_after": after["release"],
        "health_status_line": restored["health_status_line"],
        "presented_sha256": restored["presented_sha256"],
        "containers": rows, "markers": after["markers"],
        "credentials_preserved": before["secrets"] == after["secrets"],
        "certificate_preserved": before["certificate"] == after["certificate"],
    }
    assert all(preflight[key] for key in ("snapshot_taken", "activated_probe_release",
                                          "failed_after_activation", "rollback_started")), preflight
    assert not preflight["rollback_failed"], "bootstrap reported a failed automatic rollback"
    assert after["release"] == before["release"], "the previous release was not reactivated"
    assert restored["presented_sha256"] == before["certificate"], "proxy presents another certificate"
    assert after["markers"]["postgres_rows"] == 1 and after["markers"]["storage_file"],         "data was lost by the bootstrap rollback"
    assert result["credentials_preserved"], "the bootstrap rollback changed credentials"
    assert result["certificate_preserved"], "the bootstrap rollback replaced the certificate"

    result["rerun"] = bootstrap(evidence_dir / "bootstrap-after-rollback.log")
    healthy = wait(lambda: (v := handshake()) and " 200 " in v["health_status_line"] + " " and v,
                   300, "HTTPS health after the bootstrap rerun")
    wait(lambda: (r := containers()) and containers_ready(r) and r, 600,
         "healthy containers after the bootstrap rerun")
    result["rerun"].update({"release": active_release(), "markers": markers_present(),
                            "health_status_line": healthy["health_status_line"],
                            "credentials_preserved": secret_fingerprints() == before["secrets"]})
    assert result["rerun"]["release"] == before["release"], "rerun activated another release"
    assert result["rerun"]["markers"]["postgres_rows"] == 1, "data was lost by the rerun"
    assert result["rerun"]["credentials_preserved"], "the rerun changed credentials"
    return result


def prepare_upgrade_plan(baseline: str) -> set[str]:
    """Create the initial applied plan with the installed version's verified inventory."""
    code = """
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

root = Path(sys.argv[1])
config = root / "config"
spec = importlib.util.spec_from_file_location("installed_planner", root / "runtime" / "deployment-plan.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
inventory = json.loads((config / "deployment-services.json").read_text())
plan_path = config / "deployment-plan.json"
if plan_path.exists():
    installed = json.loads(plan_path.read_text())
    if not installed.get("setup_pending"):
        raise SystemExit("refusing to replace an already applied deployment plan")
plan = module.create_modular_plan(inventory, "core", sys.argv[2], [])
plan_path.write_text(json.dumps(plan) + chr(10), encoding="utf-8")
# A plan with a Worker is applied only when the Wizard completes; before that CORE refuses
# the enrollment of a recreated Worker and it restarts forever.
(config / "installation.json").write_text(
    json.dumps({"completed_at": datetime.now(timezone.utc).isoformat(), "version": sys.argv[2]}) + chr(10), encoding="utf-8")
print(json.dumps(plan["services"]))
"""
    services = set(json.loads(run("python3", "-c", code, str(INSTALL_ROOT), baseline,
                                  cwd=INSTALL_ROOT).stdout))
    if baseline == "0.0.6.19" and not RETIRED_SERVICES <= services:
        raise RuntimeError("legacy plan did not select both retired services")
    return services


def validate_candidate(package: Path, update_manifest: Path, baseline: str, expected_sha: str,
                       work: Path) -> tuple[str, Path]:
    """Validate the exact archive from the release job, not an overlay of old files."""
    sys.path.insert(0, str(ROOT))
    from core.release_contract import validate_release_contract
    from core.update_protocol import validate_manifest, version_tuple

    key = ROOT / "installer" / "update-public.pem"
    manifest = json.loads(update_manifest.read_text(encoding="utf-8"))
    validate_manifest(manifest, key, current=baseline, expected_channel="stable")
    version = manifest["version"]
    if version_tuple(version) <= version_tuple(baseline):
        raise RuntimeError(f"candidate {version} is not newer than {baseline}")
    with package.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != manifest["sha256"]:
            raise RuntimeError("candidate archive does not match signed update manifest")
    payload = work / "candidate"
    payload.mkdir()
    run("python3", str(ROOT / "scripts/safe-extract.py"), str(package), str(payload))
    contract = json.loads((payload / "manifest.json").read_text(encoding="utf-8"))
    validate_release_contract(contract, payload, key)
    if (contract["version"], contract["source_commit_sha"], contract["channel"]) != (
            version, expected_sha, "stable"):
        raise RuntimeError("candidate runtime identity does not match the release job")
    return version, payload


def plan_after_upgrade(saved: dict, payload: Path, version: str, updater: str) -> dict:
    """The applied plan the installed updater must leave behind.

    Since 0.0.6.37 it refreshes the plan's release metadata; older updaters leave it untouched.
    """
    if "sync_plan_for_release" not in updater:
        return saved
    from core.deployment_plan import sync_plan_for_release

    inventory = json.loads((payload / "config" / "deployment-services.json").read_text(encoding="utf-8"))
    return sync_plan_for_release(saved, inventory, version)


def legacy_compose_regression(payload: Path, plan_services: set[str], evidence_dir: Path) -> None:
    """Prove Compose rejects explicit legacy service selection against a mutated temp copy.

    This negative check is not an update package: do not modify or re-sign the actual
    candidate. Compose config does not start any containers or alter the saved plan.
    """
    import yaml

    config = payload / "docker-compose.yml"
    work = payload.parent
    # Compose resolves `env_file: .env` against the project directory.
    env = payload / ".env"
    env.write_bytes((INSTALL_ROOT / ".env").read_bytes())
    env.chmod(0o600)
    run("python3", str(payload / "scripts/update-runtime-env.py"), str(env), str(payload / "manifest.json"),
        (payload / "VERSION").read_text(encoding="utf-8").strip())
    # Keep paths relative to the signed Compose tree while testing temp input.
    base = ("docker", "compose", "--project-directory", str(payload), "--env-file", str(env))
    for service in sorted(plan_services & RETIRED_SERVICES):
        run(*base, "-f", str(config), "config", "--quiet", service)
    modified = yaml.safe_load(config.read_text(encoding="utf-8"))
    for service in RETIRED_SERVICES:
        del modified["services"][service]
    broken = work / "without-retired.yml"
    broken.write_text(yaml.safe_dump(modified, sort_keys=False), encoding="utf-8")
    for service in sorted(RETIRED_SERVICES):
        result = run(*base, "-f", str(broken), "config", "--quiet", service, check=False)
        (evidence_dir / f"without-{service}.log").write_text(result.stderr, encoding="utf-8")
        if result.returncode == 0 or f"no such service: {service}" not in result.stderr.lower():
            raise RuntimeError(f"missing {service} did not cause an unknown-service Compose failure")


def check_upgrade_health(services: set[str], *, retired: bool = False) -> dict:
    wanted = services - RETIRED_SERVICES if retired else services
    try:
        rows = wait(lambda: (result := containers()) and containers_ready(result, expected=wanted) and result,
                    600, "all expected deployment services healthy")
    except RuntimeError as error:
        raise RuntimeError(f"{error}; containers: {containers()}") from error
    if retired:
        for row in rows:
            if row["service"] in RETIRED_SERVICES and row["state"] != "exited":
                raise RuntimeError(f"retired service {row['service']} did not terminate")
    health = wait(lambda: (value := handshake()) and " 200 " in value["health_status_line"] + " " and value,
                  300, "HTTPS health")
    if health["presented_sha256"] != certificate_sha256():
        raise RuntimeError("proxy presented a different certificate")
    return {"running_services": sorted(r["service"] for r in rows if r["state"] == "running"),
            "https": health}


def qualify_upgrade(args, report: dict, evidence_dir: Path) -> None:
    baseline = args.upgrade_from
    if baseline == "latest":
        request = urllib.request.Request(f"{RELEASES_API}/latest", headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"} if os.getenv("GITHUB_TOKEN") else {})
        with urllib.request.urlopen(request, timeout=30) as response:
            release = json.load(response)
        baseline = release["tag_name"]
        if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", baseline) or release["draft"] or release["prerelease"]:
            raise RuntimeError("latest published release is not a stable CORE release")
    report["installed_version"] = baseline
    steps = report["steps"]
    with tempfile.TemporaryDirectory(prefix="vertep-upgrade-evidence-") as directory:
        version, payload = validate_candidate(args.package, args.update_manifest, baseline,
                                              report["sha"], Path(directory))
        overrides = {"VERTEP_DOWNLOAD_ORIGIN": f"{RELEASES_API}/tags/{baseline}"}
        steps["bootstrap"] = bootstrap(evidence_dir / "bootstrap-old.log", overrides)
        if env_values().get("VERTEP_VERSION") != baseline:
            raise RuntimeError("bootstrap did not install the requested baseline")
        services = prepare_upgrade_plan(baseline)
        steps["bootstrap_applied"] = bootstrap(evidence_dir / "bootstrap-old-applied.log", overrides)
        plan = INSTALL_ROOT / "config" / "deployment-plan.json"
        expected_plan = plan_after_upgrade(json.loads(plan.read_bytes()), payload, version,
                                           (INSTALL_ROOT / "scripts" / "vertep").read_text(encoding="utf-8"))
        steps["baseline_health"] = check_upgrade_health(services)
        write_markers()
        if baseline == "0.0.6.19":
            legacy_compose_regression(payload, services, evidence_dir)
            steps["regression"] = "Compose rejects each omitted retired service"
        updater = str(INSTALL_ROOT / "scripts" / "vertep")
        steps["installed_updater_sha256"] = hashlib.sha256(Path(updater).read_bytes()).hexdigest()
        # Prevent independently scheduled stable updates from racing the test.
        run("systemctl", "stop", "vertep-update.timer", "vertep-update.path")
        for action in ("prefetch-update", "apply-update"):
            result = run(updater, action, str(args.package), version, check=False, timeout=1500,
                         env={**os.environ, "VERTEP_UPDATE_TRANSACTION_ID": uuid.uuid4().hex})
            (evidence_dir / f"{action}.log").write_text(result.stdout + result.stderr, encoding="utf-8")
            if result.returncode:
                raise RuntimeError(f"installed {baseline} updater failed {action}; see evidence")
        if active_release() != version or json.loads(plan.read_bytes()) != expected_plan:
            raise RuntimeError("upgrade did not activate candidate with the saved deployment plan")
        steps["upgrade_health"] = check_upgrade_health(services, retired=True)
        steps["upgrade_markers"] = markers_present()
        if steps["upgrade_markers"] != {"postgres_rows": 1, "storage_file": True}:
            raise RuntimeError("persisted data was not retained across the upgrade")
        result = run(updater, "rollback", check=False, timeout=1500)
        (evidence_dir / "rollback.log").write_text(result.stdout + result.stderr, encoding="utf-8")
        if result.returncode or active_release() != baseline:
            raise RuntimeError("verified snapshot did not restore the signed baseline; see evidence")
        steps["rollback_health"] = check_upgrade_health(services)
        steps["rollback_markers"] = markers_present()
        if steps["rollback_markers"] != {"postgres_rows": 1, "storage_file": True}:
            raise RuntimeError("persisted data was not retained across rollback")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--upgrade-from", choices=("0.0.6.19", "latest"))
    parser.add_argument("--package", type=Path)
    parser.add_argument("--update-manifest", type=Path)
    arguments = parser.parse_args()
    if bool(arguments.upgrade_from) != bool(arguments.package and arguments.update_manifest):
        parser.error("--upgrade-from requires --package and --update-manifest")
    evidence_dir = arguments.output.parent
    evidence_dir.mkdir(parents=True, exist_ok=True)
    os_release = dict(line.split("=", 1) for line in
                      Path("/etc/os-release").read_text().splitlines() if "=" in line)
    report: dict = {
        "issue": 388, "criterion": "B3",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        # Runs as root in a checkout owned by the runner user.
        "sha": run("git", "-c", f"safe.directory={ROOT}", "rev-parse", "HEAD", cwd=ROOT).stdout.strip(),
        "environment": {"os": os_release.get("PRETTY_NAME", "").strip('"'),
                        "machine": platform.machine(), "kernel": platform.release()},
        "steps": {}, "result": "FAIL",
    }
    if arguments.upgrade_from:
        report["criterion"] = "B1 signed legacy upgrade"
        try:
            qualify_upgrade(arguments, report, evidence_dir)
            report["result"] = "PASS"
        except (AssertionError, RuntimeError, OSError, subprocess.SubprocessError, ValueError) as error:
            report["error"] = str(error)[-4000:]
        finally:
            arguments.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: report.get(key) for key in ("result", "installed_version", "error")}))
        return 0 if report["result"] == "PASS" else 1

    steps = report["steps"]
    try:
        steps["bootstrap"] = bootstrap(evidence_dir / "bootstrap-first.log")
        report["installed_version"] = env_values().get("VERTEP_VERSION")
        steps["containers"] = wait(lambda: (rows := containers()) and containers_ready(rows) and rows,
                                   600, "healthy containers")
        first = wait(lambda: (value := handshake()) and " 200 " in value["health_status_line"] + " "
                     and value, 300, "HTTPS health")
        installed = certificate_sha256()
        assert first["presented_sha256"] == installed, "proxy presents a different certificate"
        steps["https"] = {**first, "installed_sha256": installed}

        steps["checkout_core"] = use_checkout_core_image()
        renew_certificate()
        renewed = certificate_sha256()
        assert renewed != installed, "renewal did not replace the certificate"
        reloaded = wait(lambda: (value := handshake())["presented_sha256"] == renewed and value,
                        120, "proxy reload with the renewed certificate")
        steps["renewal"] = {"before_sha256": installed, "after_sha256": renewed,
                            "presented_sha256": reloaded["presented_sha256"],
                            "health_status_line": reloaded["health_status_line"]}

        write_markers()
        secrets_before = secret_fingerprints()
        steps["rerun"] = bootstrap(evidence_dir / "bootstrap-rerun.log")
        steps["containers_after_rerun"] = wait(
            lambda: (rows := containers()) and containers_ready(rows) and rows, 600,
            "healthy containers after the rerun")
        after = wait(lambda: (value := handshake()) and " 200 " in value["health_status_line"] + " "
                     and value, 300, "HTTPS health after the rerun")
        persisted = markers_present()
        secrets_after = secret_fingerprints()
        steps["persistence"] = {
            **persisted, "certificate_kept": after["presented_sha256"] == renewed,
            "credentials_kept": secrets_before == secrets_after,
            "changed_credentials": sorted(key for key in secrets_before
                                          if secrets_before.get(key) != secrets_after.get(key)),
            "health_status_line": after["health_status_line"]}
        assert persisted["postgres_rows"] == 1 and persisted["storage_file"], "data was lost on rerun"
        assert steps["persistence"]["certificate_kept"], "rerun replaced the renewed certificate"
        assert steps["persistence"]["credentials_kept"], "rerun changed generated credentials"
        steps["failure_rollback"] = bootstrap_failure_rollback(evidence_dir)
        report["result"] = "PASS"
    except (AssertionError, RuntimeError, OSError, subprocess.SubprocessError, ValueError) as error:
        report["error"] = str(error)[-4000:]
    finally:
        try:
            logs = compose("logs", "--no-color", "--tail", "200", check=False)
            text = logs.stdout + logs.stderr
        except OSError as error:  # bootstrap failed before Docker was installed
            text = f"compose logs unavailable: {error}"
        (evidence_dir / "compose-logs.txt").write_text(text, encoding="utf-8")
        arguments.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: report.get(key) for key in ("result", "installed_version", "error")}))
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
