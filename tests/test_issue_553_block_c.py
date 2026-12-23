"""Regression tests for Issue #553 Block C (C14, C15, C18, C19, C24, C26, C29, C30)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import warnings
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from core import components as c
from core.module.catalog import SYSTEM_COMPONENTS
from core.module.lifecycle import LifecycleError, ModuleLifecycle, bundled_manifest
from core.module.manifest import ModuleManifest
from core.module.packages import verify_package
from core.module.sources import Source, SourceResolver
from core.module.trust import Publisher, TrustStore
from lab.governance import GitHubApiTransport
from tests.test_module_trust_isolation import CONTAINER, pem, sign

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str, module_name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── C14: bundled publisher same-version move to signed container ─────────


def test_c14_update_manager_fetches_signed_package_for_same_version_bundled_module(tmp_path, monkeypatch):
    from core.app import app
    from core.api import nodes as nodes_api
    from core.workflow.runtime import WorkflowRuntime

    dag = tmp_path / "dag"
    dag.mkdir()
    (dag / "c.json").write_text(json.dumps({"name": "C", "version": "1.0.0", "tasks": [{"id": "a", "type": "text_generation"}]}))
    for name, value in {
        "CONFIG_ROOT": str(tmp_path / "config"),
        "DATA_ROOT": str(tmp_path / "data"),
        "UPDATE_STATE_DIR": str(tmp_path / "update"),
        "VERTEP_MODULE_LIFECYCLE_ROOT": str(tmp_path / "lc"),
        "VERTEP_MODULE_PLACEMENT_FILE": str(tmp_path / "placement.json"),
        "WORKFLOW_STATE_ROOT": str(tmp_path / "wf"),
        "VERTEP_MODULE_AUDIT_FILE": str(tmp_path / "audit.jsonl"),
        "VERTEP_MODULE_TRUST_ROOT": str(tmp_path / "config" / "module-trust"),
        "NODE_ROLE": "core",
    }.items():
        monkeypatch.setenv(name, value)

    key = Ed25519PrivateKey.generate()
    pub_pem = pem(key).decode()
    trust_dir = tmp_path / "config" / "module-trust"
    trust_dir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "installation.json").write_text(
        json.dumps({"completed_at": "2026-11-28T00:00:00Z"}), encoding="utf-8"
    )
    (trust_dir / "publishers.json").write_text(json.dumps({
        "vertep": {"keys": {"vertep-modules-1": pub_pem}, "repositories": ["github.com/fylypovych/vertep"]}
    }), encoding="utf-8")

    runtime = WorkflowRuntime(dag)
    monkeypatch.setattr("core.workflow.runtime.workflow_runtime", lambda: runtime)
    monkeypatch.setattr("core.workflow.runtime.module_runtime", lambda: runtime)
    monkeypatch.setattr(nodes_api, "_advisories", lambda: [])

    runtime.lifecycle.install_bundled("publisher")
    version = runtime.lifecycle.record("publisher")["version"]
    assert "bundled" in runtime.lifecycle.record("publisher")["package"]

    signed_manifest = {
        "schema_version": "2.0",
        "name": "publisher",
        "module_id": "publisher",
        "version": version,
        "kind": "application",
        "capabilities": ["publishing"],
        "publisher": "vertep",
        "provenance": {"repository": "github.com/fylypovych/vertep"},
        "container": CONTAINER,
        "permissions": [],
        "migrations": [],
    }
    signed_pkg = sign(key, signed_manifest, {}, signer="vertep-modules-1")

    with TestClient(app):
        sources = nodes_api._module_sources()
        sources.cache.put("publisher", version, json.dumps(signed_pkg).encode("utf-8"))
        runtime.modules.set_placement("publisher", ["node-1"])
        manager = nodes_api._update_manager()
        resolved = manager.package_for("publisher", version)
        assert "bundled" not in resolved
        assert resolved["signature"] == signed_pkg["signature"]
        plan = manager.plan({"publisher": version})
        step = next(s for s in plan["steps"] if s["component"] == "publisher")
        assert step["moves_into_container"] is True
        assert step["from"] == version and step["to"] == version


# ── C15: rollback dedicated roles & /api/health/ready readiness probe ────


@pytest.mark.parametrize("module,expected_service", [
    ("image", "comfyui"),
    ("text", "ollama"),
    ("audio", "tts"),
    ("publisher", "publisher-worker"),
    ("backup", "backup-service"),
    ("monitoring", "grafana"),
])
def test_c15_vertep_rollback_resolves_selected_modules_from_the_restored_plan(tmp_path, module, expected_service, monkeypatch):
    from core.deployment_plan import create_modular_plan, deployment_services
    monkeypatch.setenv("GPU_VENDOR", "nvidia")
    if shutil.which("bash") is None:
        pytest.skip("requires POSIX bash")
    vertep = (ROOT / "scripts" / "vertep").read_text(encoding="utf-8")
    func_start = vertep.index("selected_runtime_services(){")
    func_body = vertep[func_start:vertep.index("\n}\n", func_start) + 3]
    inventory = deployment_services(ROOT / "config" / "deployment-services.json")

    def resolve(node_kind, modules):
        plan = tmp_path / f"{node_kind}-{'-'.join(modules)}.json"
        plan.write_text(json.dumps(create_modular_plan(inventory, node_kind, "0.0.0.1", modules)), encoding="utf-8")
        script = f'ROOT="{tmp_path}"\n{func_body}\nselected_runtime_services "{plan}"\n'
        result = subprocess.run([shutil.which("bash"), "-c", script], capture_output=True, text=True, check=True)
        return result.stdout.splitlines()

    services = resolve("worker", [module])
    assert expected_service in services and "worker" in services
    assert "migrate" not in services and "core" not in services
    # A full CORE also runs the system Worker and the web UI.
    assert {"core", "worker"} <= set(resolve("core", []))

    # Without a native schema-2 plan nothing is resolved (so vertep exits 1 cleanly).
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({"role": "gpu", "services": ["comfyui"]}), encoding="utf-8")
    unknown = subprocess.run(
        [shutil.which("bash"), "-c", f'ROOT="{tmp_path}"\n{func_body}\nselected_runtime_services "{legacy}"\n'],
        capture_output=True, text=True, check=True,
    )
    assert unknown.stdout.strip() == ""


def test_c15_readiness_checks_use_api_health_ready(tmp_path, monkeypatch):
    vertep = (ROOT / "scripts" / "vertep").read_text(encoding="utf-8")
    assert "$core_url/api/health/ready" in vertep
    assert "$core_url/api/health\"" not in vertep

    agent = _load_script("update-agent.py", "update_agent_c15")
    called = []
    monkeypatch.setattr(agent, "drain_is_coordinated_elsewhere", lambda: False)
    monkeypatch.setattr(agent, "core_json", lambda path: called.append(path) or {"ready": True})
    agent.verify_restored_release()
    assert called == ["/api/health/ready"]


# ── C18: component path normalization preserves .github/ ─────────────────


def test_c18_component_impact_preserves_dot_github():
    cli = _load_script("component-release.py", "component_release_c18")
    for paths in ([".github/workflows/ci.yml"], ["./.github/workflows/release.yml"]):
        result = c.impact(paths)
        assert result.full_suite is True
        assert "core" in result.components
        assert "unknown" not in result.reasons
    assert "core" in cli.cmd_impact(type("A", (), {"files": ["./.github/workflows/release.yml"], "base": None, "head": "HEAD"})())["components"]


# ── C19: bootstrap mirror sha256, LAB signature verification, pinned trust


def test_c19_bootstrap_mirror_sha256_extracts_digest_and_bundle_includes_lab():
    bs = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
    assert 'if "config/deployment-services.json" not in files:' in bs
    assert "sha256sum -c - >/dev/null" in bs
    bundle = _load_script("build-runtime-bundle.py", "bundle_c19")
    assert bundle.FILES.get("bootstrap-lab.sh") == "bootstrap-lab.sh"


def test_c19_bootstrap_refuses_tampered_lab_bootstrap(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("requires POSIX bash")
    from tests.test_bootstrap_install_target import _functions, _install_mock_tools, _write_signed_lab_fixture

    install_root, lab_root = tmp_path / "opt-vertep", tmp_path / "opt-lab"
    install_root.mkdir()
    lab_root.mkdir()
    pub_path, manifest_path = _write_signed_lab_fixture(tmp_path, tag="0.0.3.77", tamper_script=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _install_mock_tools(bin_dir, tmp_path / "curl-calls.txt", {"0.0.3.77": manifest_path})
    script = (
        'fail(){ printf "VERTEP: %s\\n" "$*" >&2; exit 1; }\n'
        'progress(){ printf "==> %s\\n" "$*"; }\n'
        + _functions()
        + "\nselect_install_target\n"
    )
    res = subprocess.run(
        [shutil.which("bash"), "-c", f'INSTALL_ROOT="{install_root}"\n{script}'],
        env={"PATH": str(bin_dir), "VERTEP_LAB_ROOT": str(lab_root),
             "VERTEP_INSTALL_TARGET": "lab", "VERTEP_BOOTSTRAP_PUBLIC_KEY": str(pub_path)},
        capture_output=True, text=True, timeout=30,
    )
    assert res.returncode == 1
    assert "checksum verification failed" in res.stderr
    assert "LAB-BOOTSTRAP" not in res.stdout


def test_c19_bootstrap_lab_embeds_pinned_publishers_without_raw_main_fetch():
    lab_sh = (ROOT / "bootstrap-lab.sh").read_text(encoding="utf-8")
    assert "raw.githubusercontent.com" not in lab_sh
    match = re.search(r"<<'VERTEP_MODULE_TRUST'\n(.*?)\nVERTEP_MODULE_TRUST", lab_sh, re.S)
    assert match is not None
    embedded = json.loads(match.group(1))
    repo_trust = json.loads((ROOT / "config" / "module-trust" / "publishers.json").read_text(encoding="utf-8"))
    assert embedded == repo_trust


# ── C24: SYSTEM_COMPONENTS guard & GitHub releases pagination ────────────


def test_c24_lifecycle_and_api_block_web_ui_and_sources_paginate(tmp_path, monkeypatch):
    lc = ModuleLifecycle(tmp_path / "lc", lambda p: ModuleManifest.from_dict(p["manifest"]))
    for op in (
        lambda: lc.install_bundled("web-ui"),
        lambda: lc.install({"bundled": "web-ui", "manifest": bundled_manifest("web-ui"), "files": {}}),
        lambda: lc.activate("web-ui"),
        lambda: lc.deactivate("web-ui"),
        lambda: lc.rollback("web-ui"),
        lambda: lc.uninstall("web-ui", confirmed=True),
        lambda: lc.purge("web-ui", confirmed=True),
    ):
        with pytest.raises(LifecycleError, match="System component"):
            op()

    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("NODE_ROLE", "core")
    monkeypatch.setenv("VERTEP_MODULE_LIFECYCLE_ROOT", str(tmp_path / "lc2"))
    monkeypatch.setenv("VERTEP_MODULE_PLACEMENT_FILE", str(tmp_path / "p.json"))
    monkeypatch.setenv("WORKFLOW_STATE_ROOT", str(tmp_path / "wf"))
    monkeypatch.setenv("VERTEP_MODULE_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    from core.app import app
    from core.workflow.runtime import WorkflowRuntime
    dag = tmp_path / "dag"
    dag.mkdir()
    (dag / "c.json").write_text(json.dumps({"name": "C", "version": "1.0.0", "tasks": [{"id": "a", "type": "text_generation"}]}))
    runtime = WorkflowRuntime(dag)
    monkeypatch.setattr("core.workflow.runtime.workflow_runtime", lambda: runtime)
    monkeypatch.setattr("core.workflow.runtime.module_runtime", lambda: runtime)
    client = TestClient(app)
    assert "web-ui" in SYSTEM_COMPONENTS
    r1 = client.put("/api/nodes/module-registry/placement/web-ui", json={"node_ids": ["n1"]})
    r2 = client.post("/api/nodes/module-registry/sources/install",
                     json={"module_id": "web-ui", "source": "https://github.com/acme/web-ui"})
    r3 = client.post("/api/nodes/module-registry/sources/update",
                     json={"module_id": "web-ui"})
    assert r1.status_code == 409
    assert r2.status_code == 409
    assert r3.status_code == 409

    # GitHub Releases pagination (> 100 items across 2 pages)
    page1 = [{"tag_name": f"other.{i}", "draft": False, "prerelease": False, "assets": []} for i in range(100)]
    page2 = [{
        "tag_name": "notes.0.0.2.1",
        "draft": False,
        "prerelease": False,
        "assets": [{"name": "package.json", "browser_download_url": "https://github.com/acme/notes/releases/download/notes.0.0.2.1/package.json"}],
    }]
    responses = {
        "https://api.github.com/repos/acme/notes/releases?per_page=100": json.dumps(page1).encode(),
        "https://api.github.com/repos/acme/notes/releases?per_page=100&page=2": json.dumps(page2).encode(),
    }
    resolver = SourceResolver(lambda url: responses[url])
    found = resolver.releases(Source("github", "acme/notes"), "notes")
    assert [item["version"] for item in found] == ["0.0.2.1"]


# ── C26: release.yml minimal permissions, trap, comfyui-amd matrix ───────


def test_c26_release_workflow_hardening_and_comfyui_amd():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    assert wf["permissions"] == {"contents": "read"}
    # prepare reads CI runs to test only the change since the last green commit (17.12.2026).
    assert wf["jobs"]["prepare"]["permissions"] == {"contents": "read", "actions": "read"}
    assert wf["jobs"]["release-gate"]["permissions"] == {"contents": "read", "actions": "read"}
    assert wf["jobs"]["build-module-images"]["permissions"] == {"contents": "read", "packages": "write"}
    assert wf["jobs"]["build-images"]["permissions"] == {"contents": "read", "packages": "write"}
    assert wf["jobs"]["publish-release"]["permissions"] == {"contents": "write", "packages": "write"}

    matrix = wf["jobs"]["build-images"]["strategy"]["matrix"]["include"]
    amd = [item for item in matrix if item["name"] == "comfyui-amd"]
    assert amd == [{"name": "comfyui-amd", "file": "docker/comfyui-amd/Dockerfile", "platforms": "linux/amd64"}]

    create_step = next(s for s in wf["jobs"]["prepare-release-artifacts"]["steps"]
                       if s.get("name") == "Create signed runtime release")
    assert 'trap \'rm -f "$signing_key"\' EXIT' in create_step["run"]

    qualify = _load_script("qualify-release.py", "qualify_c26")
    assert "comfyui-amd" in qualify.ARM64_EXEMPT_SERVICES


# ── C29: container hardening, atomic .env rollback, backup orphan cleanup ─


def test_c29_compose_hardening_and_web_ui_non_root():
    compose = yaml.safe_load((ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8"))
    for name, service in compose["services"].items():
        assert "no-new-privileges:true" in (service.get("security_opt") or []), name
        assert "ALL" in (service.get("cap_drop") or []), name

    amd = yaml.safe_load((ROOT / "deploy" / "docker-compose.amd.yml").read_text(encoding="utf-8"))
    assert "ALL" in (amd["services"]["comfyui"].get("cap_drop") or [])
    assert "no-new-privileges:true" in (amd["services"]["comfyui"].get("security_opt") or [])

    web_df = (ROOT / "docker" / "web-ui" / "Dockerfile").read_text(encoding="utf-8")
    assert "USER nginx" in web_df


def test_c29_apply_deployment_atomic_rollback_preserves_0600_and_backup_cleans_orphans(tmp_path, monkeypatch):
    apply = _load_script("apply-deployment.py", "apply_c29")
    env_file = tmp_path / ".env"
    apply._atomic_write_text(env_file, "SECRET=1\n", 0o600)
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert env_file.read_text(encoding="utf-8") == "SECRET=1\n"

    import services.backup_service as bs
    monkeypatch.setenv("BACKUP_ROOT", str(tmp_path / "backups"))
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", "a" * 64)
    monkeypatch.setattr(bs, "_sources", lambda: [])
    monkeypatch.setattr(bs, "_archive", lambda path, include_files=True: path.write_bytes(b"tar-bytes"))
    monkeypatch.setenv("BACKUP_REMOTE_CMD", "synthetic-transfer")
    monkeypatch.setattr(bs, "_remote_copy", lambda path: (_ for _ in ()).throw(RuntimeError("remote upload failed")))
    with pytest.raises(RuntimeError, match="remote upload failed"):
        bs._create_snapshot("full")
    assert list((tmp_path / "backups").glob("*.vtbackup")) == []
    assert list((tmp_path / "backups").glob("*.json")) == []


# ── C30: draft check, LAB pagination, web-ui core_compatibility, tarfile ─


def test_c30_component_workflow_draft_check_governance_pagination_webui_compat_and_tar(tmp_path):
    comp_wf = (ROOT / ".github" / "workflows" / "component-release.yml").read_text(encoding="utf-8")
    draft_publisher = (ROOT / "scripts" / "publish-component-draft.sh").read_text(encoding="utf-8")
    assert "draft: .draft" in comp_wf  # The planner sees both draft and published releases.
    assert "bash scripts/publish-component-draft.sh" in comp_wf
    assert draft_publisher.index("-F draft=true") < draft_publisher.index("git push origin")
    assert draft_publisher.index("if .draft then") < draft_publisher.index("-F draft=false")
    assert draft_publisher.index('[[ $(read_tag) == "$sha" ]]') < draft_publisher.index("-F draft=false")

    # GitHubApiTransport.find_duplicates & comment_issue paginate > 100 entries.
    pages = {
        "/issues?state=all&per_page=100&page=1": [{"number": i, "title": f"Noise {i}"} for i in range(100)],
        "/issues?state=all&per_page=100&page=2": [{"number": 201, "title": "Exact target title"}],
        "/issues/201/comments?per_page=100&page=1": [{"body": f"c{i}"} for i in range(100)],
        "/issues/201/comments?per_page=100&page=2": [],
    }
    calls = []

    class _PagedTransport(GitHubApiTransport):
        def _request(self, method, path, payload=None):
            calls.append((method, path))
            if method == "GET" and path == "/issues/201":
                return {"number": 201}
            if method == "POST":
                return {"id": 999}
            return pages[path]

    tr = _PagedTransport("owner/repo", token="tok")
    assert [d["number"] for d in tr.find_duplicates("Exact target title")] == [201]
    res = tr.comment_issue(201, "Summary")
    assert res["commented"] is True
    assert ("GET", "/issues?state=all&per_page=100&page=2") in calls
    assert ("GET", "/issues/201/comments?per_page=100&page=2") in calls

    # web-ui manifest enforces min core version 0.0.6.47 (shared file API #651).
    manifest = ModuleManifest.from_dict(bundled_manifest("web-ui"))
    assert manifest.core_compatibility == {"min": "0.0.6.47"}
    assert manifest.core_compatible("0.0.6.46") is False
    assert manifest.core_compatible("0.0.6.47") is True

    # _safe_extract passes filter="data" without deprecation warning.
    import services.backup_service as bs
    archive_path = tmp_path / "sample.tar.gz"
    with tarfile.open(archive_path, "w:gz") as tar:
        info = tarfile.TarInfo("hello.txt")
        data = b"hello"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    dest = tmp_path / "out"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        with tarfile.open(archive_path, "r:gz") as tar:
            bs._safe_extract(tar, dest)
    assert not [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert (dest / "hello.txt").read_bytes() == b"hello"
