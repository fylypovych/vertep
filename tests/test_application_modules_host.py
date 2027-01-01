"""Application module containers on a node whose Worker has no Docker access.

The Worker asks the host executor (vertep-deployment.service) through
config/application-modules/request.json; the host verifies each package again,
starts the hardened container on the module's own network, joins only CORE
(alias ``core``) and the Worker to it and reports the state back.
"""

import importlib.util
import json
import stat
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest


def executor():
    path = Path(__file__).parents[1] / "scripts" / "apply-deployment.py"
    spec = importlib.util.spec_from_file_location("apply_deployment_modules", path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def manifest(module_id="brands", version="0.0.4.16"):
    return SimpleNamespace(kind="application", module_id=module_id, version=version,
                           container={"image": "ghcr.io/x/m@sha256:" + "0" * 64, "port": 8080}, resource_requirements={},
                           migrations=[{"id": "001", "version": version}],
                           to_dict=lambda: {"module_id": module_id, "version": version, "kind": "application"})


def test_host_executor_starts_verified_modules_and_joins_only_core_and_worker(monkeypatch, tmp_path):
    from core.module import packages, trust
    from worker import application_container as containers
    apply = executor()
    (tmp_path / "config/application-modules").mkdir(parents=True)
    request = tmp_path / apply.MODULE_REQUEST
    request.write_text(json.dumps({"modules": [
        {"module_id": "brands", "package": {"ok": True}, "token": "t-brands"},
        {"module_id": "evil", "package": {"ok": False}, "token": "t-evil"}]}))
    monkeypatch.setattr(trust.TrustStore, "from_root", classmethod(lambda cls, root: None))

    def verify(package, _trust):
        if not package["ok"]:
            raise ValueError("bad signature")
        return manifest()
    monkeypatch.setattr(packages, "verify_package", verify)
    started, stopped, commands = [], [], []
    monkeypatch.setattr(containers, "start", lambda m, **options: started.append((m.module_id, options)))
    monkeypatch.setattr(containers, "stop", lambda module_id: stopped.append(module_id))

    postgres = FakePostgres()

    def runner(command, **options):
        commands.append(command)
        if command[:2] == ["docker", "ps"]:
            return SimpleNamespace(stdout="vertep-mod-old old 1.0 exited\n", returncode=0)
        if "ps" in command and "-q" in command:
            return SimpleNamespace(stdout=f"id-{command[-1]}\n", returncode=0)
        return postgres(command, **options) or SimpleNamespace(stdout="", returncode=0)

    state = apply.apply_modules(tmp_path, runner)
    # Before PostgreSQL joins, only the module's own role may log in from that network.
    assert postgres.hba.splitlines()[:2] == [
        f"host all {postgres.role('brands')} 172.30.0.0/16 scram-sha-256 # vertep-module=brands",
        "host all all 172.30.0.0/16 reject # vertep-module=brands"]
    assert postgres.hba.endswith("host all all all scram-sha-256\n") and postgres.reloaded
    assert commands.index(["docker", "network", "connect", "--alias", "module-postgres", "vertep-mod-brands", "id-postgres"]) \
        > postgres.written_at(commands)
    assert started == [("brands", {"core_url": "http://core:8080", "module_token": "t-brands", "host_port": None})]
    assert "old" in stopped  # no longer assigned
    assert ["docker", "network", "connect", "--alias", "core", "vertep-mod-brands", "id-core"] in commands
    assert ["docker", "network", "connect", "vertep-mod-brands", "id-worker"] in commands
    # Brands has its own schema: PostgreSQL joins its network under its own name, never "postgres"
    # (CORE shares the network and would resolve its DSN host there, where pg_hba rejects it).
    assert ["docker", "network", "connect", "--alias", "module-postgres", "vertep-mod-brands", "id-postgres"] in commands
    assert state["modules"] == {"brands": {"version": "0.0.4.16", "database": True,
                                           "endpoint": "http://vertep-mod-brands:8080"}}
    assert "bad signature" in state["errors"]["evil"] and "evil" not in state["requested"]
    assert not request.exists()  # consumed, so PathExists does not loop
    saved = tmp_path / apply.MODULE_STATE
    assert json.loads(saved.read_text())["requested"] == {"brands": "0.0.4.16"}
    assert stat.S_IMODE(saved.stat().st_mode) == 0o644


def test_host_container_has_no_host_port_and_stays_isolated():
    from worker.application_container import run_arguments
    arguments = run_arguments(manifest(), core_url="http://core:8080", module_token="t", host_port=None)
    assert not any(item.startswith("--publish") for item in arguments)
    assert "--network=vertep-mod-brands" in arguments and "--read-only" in arguments
    assert "--restart=unless-stopped" in arguments


def test_701_host_migrates_matching_module_without_recreation(monkeypatch, tmp_path):
    from core.module import packages, trust
    from worker import application_container as containers
    apply = executor()
    (tmp_path / "config/application-modules").mkdir(parents=True)
    (tmp_path / apply.MODULE_REQUEST).write_text(json.dumps({"modules": [
        {"module_id": "brands", "package": {}, "token": "t"},
    ]}))
    monkeypatch.setattr(trust.TrustStore, "from_root", classmethod(lambda cls, root: None))
    monkeypatch.setattr(packages, "verify_package", lambda package, store: manifest())
    monkeypatch.setattr(apply, "_attach_module_network", lambda *args, **kwargs: None)
    stopped, updates = [], []
    monkeypatch.setattr(containers, "stop", stopped.append)
    monkeypatch.setattr(containers, "start", lambda *args, **kwargs: pytest.fail("unnecessary recreate"))

    def runner(command, **kwargs):
        if command[:2] == ["docker", "ps"]:
            assert "--all" in command
            return SimpleNamespace(returncode=0, stdout=(
                "vertep-mod-brands brands 0.0.4.16 running\n"
                "vertep-mod-old old 1.0 exited\n"
                "unrelated old 1.0 running\n"))
        if command[:2] == ["docker", "inspect"]:
            return SimpleNamespace(returncode=0, stdout="brands no")
        assert command == ["docker", "update", "--restart=unless-stopped", "vertep-mod-brands"]
        updates.append(command)
        return SimpleNamespace(returncode=0, stdout="")

    state = apply.apply_modules(tmp_path, runner)
    assert not state["errors"] and "brands" in state["modules"]
    assert stopped == ["old"] and len(updates) == 1


def test_701_inventory_preserves_manifest_id_and_distinguishes_stopped_containers():
    from worker.application_container import module_inventory

    def runner(command, **kwargs):
        assert command[:3] == ["docker", "ps", "--all"]
        return SimpleNamespace(stdout=(
            "vertep-mod-mixed.case Mixed.Case 1.0 running\n"
            "vertep-mod-retrying retrying 2.0 restarting\n"
            "vertep-mod-exited exited 1.0 exited\n"
            "unrelated nonowned 1.0 running\n"), returncode=0)

    assert module_inventory(runner) == {
        "Mixed.Case": ("1.0", True), "retrying": ("2.0", True), "exited": ("1.0", False)}


def test_701_migration_refuses_nonowned_container():
    from worker.application_container import ensure_restart_policy

    def runner(command, **kwargs):
        assert command[:2] == ["docker", "inspect"]
        return SimpleNamespace(stdout="unrelated no", returncode=0)

    with pytest.raises(ValueError, match="ownership"):
        ensure_restart_policy("brands", runner)


def test_701_direct_worker_migrates_and_removes_exited_deassigned(monkeypatch, tmp_path):
    from worker import application_container as containers, application_supervisor as supervisor
    monkeypatch.setenv("VERTEP_APPLICATION_MODULES", "true")
    monkeypatch.setenv("VERTEP_APPLICATION_STATE", str(tmp_path / "ports.json"))
    monkeypatch.setattr(supervisor, "_trust", lambda: None)
    monkeypatch.setattr(supervisor, "_verified", lambda item, trust: manifest())
    monkeypatch.setattr(supervisor, "_health_error", lambda endpoint: None)
    monkeypatch.setattr(containers, "module_inventory", lambda: {
        "brands": ("0.0.4.16", True), "old": ("1.0", False)})
    stopped, updated = [], []
    monkeypatch.setattr(containers, "stop", stopped.append)
    monkeypatch.setattr(containers, "ensure_restart_policy", updated.append)
    monkeypatch.setattr(containers, "start", lambda *args, **kwargs: pytest.fail("unnecessary recreate"))

    class Client:
        def post(self, url, json):
            assert url.endswith("/node-assignments")
            return httpx.Response(200, request=httpx.Request("POST", url),
                                  json={"modules": [{"module_id": "brands", "package": {}}]})

    assert supervisor.reconcile(Client(), "http://core:8080", "local")[0]["ready"]
    assert stopped == ["old"] and updated == ["brands"]


def test_worker_asks_the_host_and_reports_the_module_it_runs(monkeypatch, tmp_path):
    from worker import application_supervisor as supervisor
    monkeypatch.setenv("VERTEP_APPLICATION_MODULES", "host")
    monkeypatch.setenv("VERTEP_APPLICATION_REQUEST_DIR", str(tmp_path))
    monkeypatch.setenv("VERTEP_APPLICATION_STATE", str(tmp_path / "worker-ports.json"))
    monkeypatch.setattr(supervisor, "_trust", lambda: None)
    monkeypatch.setattr(supervisor, "verify_package", lambda package, _trust: manifest())
    monkeypatch.setattr(supervisor.containers, "module_inventory", lambda: (_ for _ in ()).throw(AssertionError("no Docker in the Worker")))

    class Client:
        def post(self, url, json):
            if url.endswith("/node-assignments"):
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"modules": [
                    {"module_id": "brands", "version": "0.0.4.16", "package": {"signed": 1}}]})
            return SimpleNamespace(status_code=200, json=lambda: {"token": "t-brands"})

    monkeypatch.setattr("httpx.get", lambda *a, **k: httpx.Response(200, json={"ready": True}))
    inventory = supervisor.reconcile(Client(), "https://proxy:8443", "vertep")
    assert inventory[0]["ready"] is False  # the host has not started it yet
    request = json.loads((tmp_path / "request.json").read_text())
    assert request["modules"] == [{"module_id": "brands", "package": {"signed": 1}, "token": "t-brands"}]
    assert stat.S_IMODE((tmp_path / "request.json").stat().st_mode) == 0o600

    # The host consumed it and runs the module: the Worker reports it ready, asks nothing more.
    (tmp_path / "request.json").unlink()
    from datetime import datetime, timezone
    (tmp_path / "state.json").write_text(json.dumps({
        "modules": {"brands": {"version": "0.0.4.16", "endpoint": "http://vertep-mod-brands:8080"}},
        "requested": {"brands": "0.0.4.16"}, "updated_at": datetime.now(timezone.utc).isoformat()}))
    inventory = supervisor.reconcile(Client(), "https://proxy:8443", "vertep")
    assert inventory[0]["ready"] is True and inventory[0]["endpoint"] == "http://vertep-mod-brands:8080"
    assert not (tmp_path / "request.json").exists()
    assert supervisor.local_module("brands") == ("http://vertep-mod-brands:8080", "t-brands")

    monkeypatch.setattr("httpx.get", lambda *a, **k: httpx.Response(503, json={"ready": True}))
    failed, = supervisor.reconcile(Client(), "https://proxy:8443", "vertep")
    assert failed["ready"] is False and "HTTP 503" in failed["health_error"]
    assert supervisor.local_module("brands") is None


def test_module_network_failure_is_not_reported_as_connected():
    apply = executor()

    def runner(command, **_):
        if command[1] == "network":
            return SimpleNamespace(returncode=1, stderr="network connection refused")
        return SimpleNamespace(returncode=0, stdout="null")

    with pytest.raises(ValueError, match="network connection refused"):
        apply._connect_module_network("vertep-mod-monitoring", "worker-container", None, runner)

    def already_connected(command, **options):
        if command[1] == "inspect":
            return SimpleNamespace(returncode=0, stdout='{"EndpointID":"present","Aliases":["core"]}')
        return runner(command, **options)

    apply._connect_module_network("vertep-mod-monitoring", "core-container", "core", already_connected)


def test_production_worker_uses_the_host_executor_and_the_path_unit_watches_its_request():
    import yaml
    root = Path(__file__).parents[1]
    worker = yaml.safe_load((root / "deploy/docker-compose.yml").read_text())["services"]["worker"]
    assert worker["environment"]["VERTEP_APPLICATION_MODULES"] == "${VERTEP_APPLICATION_MODULES:-host}"
    assert not any("docker.sock" in str(item) for item in worker.get("volumes", []))
    assert "config/application-modules/request.json" in (root / "installer/vertep-deployment.path").read_text()


def test_runtime_bundle_ships_what_the_host_executor_imports():
    spec = importlib.util.spec_from_file_location("bundle", Path(__file__).parents[1] / "scripts/build-runtime-bundle.py")
    bundle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bundle)
    assert bundle.FILES["worker/application_container.py"] == "worker/application_container.py"
    assert bundle.FILES["config/module-trust/publishers.json"] == "runtime/module-trust/publishers.json"


def test_host_executor_never_follows_a_link_the_worker_planted(tmp_path):
    import pytest
    apply = executor()
    outside = tmp_path / "outside.json"
    outside.write_text("keep")
    (tmp_path / "config/application-modules").mkdir(parents=True)
    (tmp_path / apply.MODULE_REQUEST).symlink_to(outside)
    with pytest.raises(ValueError, match="символьним"):
        apply.apply_modules(tmp_path, lambda *a, **k: None)
    assert outside.read_text() == "keep"
    state = tmp_path / apply.MODULE_STATE
    state.symlink_to(outside)
    apply._private_json(state, {"ok": True})
    assert outside.read_text() == "keep" and not state.is_symlink()
    assert stat.S_IMODE(state.stat().st_mode) == 0o600


def _bundled(image="ghcr.io/fylypovych/vertep-module-brands@sha256:" + "1" * 64):
    from core.module.lifecycle import bundled_manifest
    manifest = bundled_manifest("brands")
    return {"bundled": "brands", "manifest": {**manifest, "container": {**manifest["container"], "image": image}}}


def test_host_takes_a_bundled_module_manifest_only_from_the_signed_bundle(monkeypatch, tmp_path):
    from worker import application_container as containers
    apply = executor()
    pinned = "ghcr.io/fylypovych/vertep-module-brands@sha256:" + "1" * 64
    shipped = _bundled(pinned)["manifest"]
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime/module-manifests.json").write_text(json.dumps({"brands": shipped}))
    (tmp_path / "config/application-modules").mkdir(parents=True)
    started = []
    monkeypatch.setattr(containers, "start", lambda m, **options: started.append(m.container))
    monkeypatch.setattr(containers, "stop", lambda module_id: None)
    runner = lambda command, **_: SimpleNamespace(stdout="", returncode=0)  # noqa: E731
    tampered = _bundled("ghcr.io/evil/brands@sha256:" + "2" * 64)
    tampered["manifest"]["container"]["port"] = 22
    for module_id, package, expected in (("brands", tampered, [shipped["container"]]),
                                         ("characters", _bundled(pinned), [])):
        started.clear()
        (tmp_path / apply.MODULE_REQUEST).write_text(json.dumps({"modules": [
            {"module_id": module_id, "package": package, "token": "t"}]}))
        state = apply.apply_modules(tmp_path, runner)
        assert started == expected  # the request's image and port are ignored
    assert "не входить" in state["errors"]["characters"]


def test_runtime_bundle_carries_the_application_module_manifests():
    text = (Path(__file__).parents[1] / "scripts/build-runtime-bundle.py").read_text()
    assert "runtime/module-manifests.json" in text and 'data.get("kind") == "application"' in text


def test_worker_trusts_its_own_release_manifest_for_a_bundled_module(monkeypatch):
    from core.module.lifecycle import bundled_manifest
    from worker import application_supervisor as supervisor
    monkeypatch.setattr("core.module.lifecycle.release_module_images",
                        lambda: {"brands": "ghcr.io/fylypovych/vertep-module-brands@sha256:" + "3" * 64})
    sent = _bundled("ghcr.io/evil/brands@sha256:" + "4" * 64)  # CORE's copy is ignored
    manifest = supervisor._verified({"module_id": "brands", "package": sent}, None)
    assert manifest.kind == "application" and manifest.container["image"].endswith("3" * 64)
    assert manifest.container["image"] == bundled_manifest("brands")["container"]["image"]
    import pytest
    with pytest.raises(ValueError):
        supervisor._verified({"module_id": "characters", "package": sent}, None)


def test_module_database_address_comes_from_either_dsn_form():
    from core.module.gateway import _database_address
    assert _database_address("host=postgres port=5432 dbname=vertep user=vertep password=secret") == ("postgres", 5432)
    assert _database_address("postgresql://vertep:secret@db.local:6432/vertep") == ("db.local", 6432)
    assert _database_address("") == (None, None)


class FakePostgres:
    """The postgres container as the host executor sees it through ``docker``."""

    def __init__(self, broken=False):
        self.hba = "local all all trust\nhost all all all scram-sha-256\n"
        self.broken, self.reloaded, self.writes = broken, False, []

    @staticmethod
    def role(module_id):
        import hashlib
        return f"mod_{module_id}_{hashlib.sha256(b'vertep').hexdigest()[:8]}"

    def written_at(self, commands):
        return max(index for index, command in enumerate(commands) if "-i" in command)

    def __call__(self, command, input=None, **_):
        if command[:3] == ["docker", "network", "inspect"]:
            return SimpleNamespace(stdout="172.30.0.0/16 \n", returncode=0)
        if command[:2] != ["docker", "exec"]:
            return None
        if "-i" in command:
            self.writes.append(input)
            self.hba = input
        elif "cat" in command:
            return SimpleNamespace(stdout=self.hba, returncode=0)
        elif "current_setting" in command[-1]:
            return SimpleNamespace(stdout="/var/lib/postgresql/data/pg_hba.conf|vertep\n", returncode=0)
        elif "pg_hba_file_rules" in command[-1]:
            return SimpleNamespace(stdout="1\n" if self.broken else "0\n", returncode=0)
        elif "pg_reload_conf" in command[-1]:
            self.reloaded = True
        return SimpleNamespace(stdout="", returncode=0)


def test_postgres_never_joins_a_module_network_when_its_access_rules_fail(tmp_path):
    apply = executor()
    postgres = FakePostgres(broken=True)
    commands = []

    def runner(command, **options):
        commands.append(command)
        if "ps" in command and "-q" in command:
            return SimpleNamespace(stdout=f"id-{command[-1]}\n", returncode=0)
        return postgres(command, **options) or SimpleNamespace(stdout="", returncode=0)

    original = postgres.hba
    import pytest
    with pytest.raises(ValueError):
        apply._attach_module_network(tmp_path, "brands", runner, database=True)
    assert postgres.hba == original and not postgres.reloaded  # restored, never loaded
    assert not any(command[:3] == ["docker", "network", "connect"] and "id-postgres" in command for command in commands)


def test_module_hba_rules_replace_their_own_and_a_reused_subnet():
    apply = executor()
    current = ("host all old_role 10.1.0.0/16 scram-sha-256 # vertep-module=brands\n"
               "host all other 10.2.0.0/16 scram-sha-256 # vertep-module=gone\n"
               "host all keep 10.3.0.0/16 scram-sha-256 # vertep-module=monitoring\n"
               "host all all all scram-sha-256\n")
    merged = apply._merge_hba(current, "brands", apply._module_hba_lines("brands", "r", ["10.2.0.0/16"]), ["10.2.0.0/16"])
    assert merged.splitlines() == [
        "host all r 10.2.0.0/16 scram-sha-256 # vertep-module=brands",
        "host all all 10.2.0.0/16 reject # vertep-module=brands",
        "host all keep 10.3.0.0/16 scram-sha-256 # vertep-module=monitoring",
        "host all all all scram-sha-256"]


def test_postgres_joined_under_the_core_name_by_an_older_release_is_reconnected(tmp_path):
    apply = executor()
    postgres = FakePostgres()
    commands = []

    def runner(command, **options):
        commands.append(command)
        if "ps" in command and "-q" in command:
            return SimpleNamespace(stdout=f"id-{command[-1]}\n", returncode=0)
        if command[:2] == ["docker", "inspect"]:
            return SimpleNamespace(stdout='{"Aliases":["postgres","vertep-postgres-1"]}\n', returncode=0)
        return postgres(command, **options) or SimpleNamespace(stdout="", returncode=0)

    apply._attach_module_network(tmp_path, "brands", runner, database=True)
    disconnect = ["docker", "network", "disconnect", "vertep-mod-brands", "id-postgres"]
    connect = ["docker", "network", "connect", "--alias", "module-postgres", "vertep-mod-brands", "id-postgres"]
    assert commands.index(disconnect) < commands.index(connect)


@pytest.mark.parametrize("refusal", [
    httpx.Response(403, json={"detail": "sensitive-response-body"}),
    httpx.Response(200, json={"token": ""}),
])
def test_host_request_waits_for_every_module_token(monkeypatch, tmp_path, caplog, refusal):
    from worker import application_supervisor as supervisor
    monkeypatch.setenv("VERTEP_APPLICATION_REQUEST_DIR", str(tmp_path))
    monkeypatch.setenv("VERTEP_APPLICATION_STATE", str(tmp_path / "worker-ports.json"))
    monkeypatch.setattr(supervisor, "_host_state", lambda: {
        "modules": {key: {"version": "0.0.4.15"} for key in ("brands", "monitoring")},
        "requested": {key: "0.0.4.15" for key in ("brands", "monitoring")},
    })
    for name in ("brands", "monitoring"):
        supervisor._save_token(name, f"old-{name}")
    desired = {key: manifest(key) for key in ("brands", "monitoring")}
    packages = {key: {"signed": key} for key in desired}

    class Client:
        refuse = True

        def post(self, url, json):
            name = json["module_id"]
            if name == "monitoring" and self.refuse:
                return refusal
            return httpx.Response(200, json={"token": f"new-{name}"})

    client = Client()
    args = (client, "https://proxy:8443", "vertep", desired, packages)
    inventory = {row["module_id"]: row for row in supervisor._reconcile_on_host(*args)}
    assert not (tmp_path / "request.json").exists()
    assert supervisor._tokens() == {key: f"old-{key}" for key in desired}
    assert not inventory["monitoring"]["ready"]
    assert "токен модуля monitoring" in inventory["monitoring"]["health_error"]
    assert "sensitive-response-body" not in caplog.text
    assert "new-brands" not in caplog.text

    client.refuse = False
    supervisor._reconcile_on_host(*args)
    request = json.loads((tmp_path / "request.json").read_text())
    assert [item["module_id"] for item in request["modules"]] == list(desired)
    assert supervisor._tokens() == {key: f"new-{key}" for key in desired}


def test_publisher_same_version_application_replaces_bundled_heartbeat(monkeypatch):
    """Both real manifests have the same ID/version; CORE rejects a duplicate before replacing inventory."""
    from pathlib import Path

    import pytest
    import yaml

    from core.module.instances import ModuleInstanceRegistry
    from core.module.manifest import ModuleManifest
    from worker import migration, node_role
    from worker.module_runtime import merge_application_inventory

    monkeypatch.setattr(node_role, "modular_plan", lambda: {"schema": 2, "selected_modules": ["publisher"]})
    root = Path(__file__).resolve().parents[1]
    local = migration.inventory()
    role = next(item for item in local if item["name"] == "publisher")
    app = yaml.safe_load((root / "modules/publisher/app/manifest.yaml").read_text(encoding="utf-8"))
    app = {**app, "origin": "application", "ready": False, "endpoint": "http://vertep-module-publisher:8080"}
    assert role["version"] == app["version"] and ModuleManifest.from_dict(role).kind == "execution"

    registry = ModuleInstanceRegistry({"core_runtime": "0.0.6.9"})
    registry.report_node("vertep", local)
    with pytest.raises(ValueError, match="Duplicate module instance on node: publisher"):
        registry.report_node("vertep", [*local, app])
    assert registry.instances("publisher")[0].endpoint is None

    registry.report_node("vertep", merge_application_inventory(local, [app]))
    [reported] = registry.instances("publisher")
    assert reported.manifest.kind == "application"
    assert reported.endpoint == app["endpoint"] and not reported.reported_ready
    assert {item.module_id for item in registry.instances()} == {item["name"] for item in local}
    registry.report_node("vertep", merge_application_inventory(local, []))
    assert registry.instances("publisher")[0].manifest.kind == "execution"


def test_host_module_metadata_follows_active_release_across_upgrade_and_rollback(tmp_path, monkeypatch):
    from core.module.trust import TrustStore
    from worker import application_container as containers

    apply = executor()
    stale_runtime = tmp_path / "runtime"
    stale_runtime.mkdir()
    prefix = "ghcr.io/fylypovych/vertep-module-brands@sha256:"
    (stale_runtime / "module-manifests.json").write_text(json.dumps({
        "brands": _bundled(prefix + "0" * 64)["manifest"],
    }))
    (tmp_path / "config/application-modules").mkdir(parents=True)
    for version, digit in (("0.0.5.74", "1"), ("0.0.5.75", "2")):
        release = tmp_path / "releases" / version
        (release / "runtime/module-trust").mkdir(parents=True)
        (release / "runtime/module-trust/publishers.json").write_text("{}")
        (release / "manifest.json").write_text("{}")
        (release / "runtime/module-manifests.json").write_text(json.dumps({
            "brands": _bundled(prefix + digit * 64)["manifest"],
        }))

    observed = []
    trust_roots = []
    monkeypatch.setattr(TrustStore, "from_root", lambda path: trust_roots.append(path))
    monkeypatch.setattr(containers, "start", lambda manifest, **kwargs: observed.append(manifest.container["image"]))
    monkeypatch.setattr(containers, "stop", lambda module: None)
    runner = lambda command, **_: SimpleNamespace(stdout="", returncode=0)
    current = tmp_path / "current"
    for version in ("0.0.5.74", "0.0.5.75", "0.0.5.74"):
        if current.is_symlink():
            current.unlink()
        current.symlink_to(f"releases/{version}", target_is_directory=True)
        (tmp_path / apply.MODULE_REQUEST).write_text(json.dumps({"modules": [
            {"module_id": "brands", "package": _bundled(prefix + "9" * 64), "token": "t"},
        ]}))
        assert apply.apply_modules(tmp_path, runner)["errors"] == {}
    assert observed == [prefix + digit * 64 for digit in "121"]
    assert trust_roots == [tmp_path / "releases" / version / "runtime/module-trust"
                           for version in ("0.0.5.74", "0.0.5.75", "0.0.5.74")]


def test_host_refuses_nonrelease_current_without_falling_back(tmp_path):
    apply = executor()
    external = tmp_path / "not-a-release"
    external.mkdir()
    (external / "manifest.json").write_text("{}")
    (tmp_path / "current").symlink_to(external, target_is_directory=True)
    import pytest
    with pytest.raises(ValueError, match="встановлених пакетів"):
        apply._module_metadata_root(tmp_path)


def test_host_missing_active_module_metadata_does_not_use_stale_flat_copy(tmp_path):
    import pytest
    apply = executor()
    package = _bundled("ghcr.io/fylypovych/vertep-module-brands@sha256:" + "1" * 64)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime/module-manifests.json").write_text(json.dumps({"brands": package["manifest"]}))
    release = tmp_path / "releases/0.0.5.75"
    (release / "runtime/module-trust").mkdir(parents=True)
    (release / "runtime/module-trust/publishers.json").write_text("{}")
    (release / "manifest.json").write_text("{}")
    (tmp_path / "current").symlink_to("releases/0.0.5.75", target_is_directory=True)
    (tmp_path / "config/application-modules").mkdir(parents=True)
    (tmp_path / apply.MODULE_REQUEST).write_text(json.dumps({"modules": [
        {"module_id": "brands", "package": package, "token": "t"},
    ]}))

    def no_docker(*args, **kwargs):
        raise AssertionError("invalid active metadata must not change any Docker containers")

    with pytest.raises(ValueError, match="маніфестів"):
        apply.apply_modules(tmp_path, no_docker)


def test_character_engine_host_uses_dns_alias_and_keeps_module_storage(monkeypatch, tmp_path):
    from datetime import datetime, timezone

    from core.module import packages, trust
    from core.module.instances import ModuleInstanceRegistry
    from core.module.manifest import ModuleManifest
    from worker import application_container as containers, application_supervisor as supervisor

    apply = executor()
    module = ModuleManifest.from_dict({
        "schema_version": "2.0", "kind": "application", "name": "character_engine",
        "version": "1.0.0", "capabilities": [], "publisher": "acme",
        "provenance": {"repository": "github.com/acme/engine"},
        "container": {"image": "ghcr.io/acme/engine@sha256:" + "0" * 64, "port": 8080},
    })
    endpoint = "http://vertep-mod-character-engine:8080"
    state_path = tmp_path / apply.MODULE_STATE
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps({
        "modules": {module.module_id: {"version": module.version, "endpoint": "http://vertep-mod-character_engine:8080"}},
        "requested": {module.module_id: module.version}, "updated_at": datetime.now(timezone.utc).isoformat(),
    }))
    monkeypatch.setenv("VERTEP_APPLICATION_REQUEST_DIR", str(state_path.parent))
    monkeypatch.setenv("VERTEP_APPLICATION_STATE", str(tmp_path / "worker-ports.json"))
    monkeypatch.setattr(trust.TrustStore, "from_root", classmethod(lambda cls, root: None))
    monkeypatch.setattr(packages, "verify_package", lambda package, store: module)
    calls = []

    def start(manifest, **options):
        arguments = containers.run_arguments(manifest, **options)
        assert "--network-alias=vertep-mod-character-engine" in arguments
        assert "--network=vertep-mod-character_engine" in arguments
        assert "--mount=type=volume,src=vertep-mod-character_engine-data,dst=/data" in arguments
        assert "--env=VERTEP_MODULE_ID=character_engine" in arguments
        calls.append(("start", manifest.module_id))

    monkeypatch.setattr(containers, "start", start)
    monkeypatch.setattr(containers, "stop", lambda module_id: calls.append(("stop", module_id)))
    monkeypatch.setattr(apply, "_attach_module_network", lambda *args, **kwargs: None)

    def health(address):
        assert address == endpoint
        calls.append(("probe", address))

    monkeypatch.setattr(supervisor, "_health_error", health)

    class Client:
        refuse = True

        def post(self, url, json):
            if self.refuse:
                return httpx.Response(403)
            return httpx.Response(200, json={"token": "test-token"})

    client = Client()
    supervisor._save_token(module.module_id, "old-test-token")

    def runner(command, **options):
        return SimpleNamespace(stdout="vertep-mod-character_engine character_engine 1.0.0 running\n", returncode=0)

    def reconcile():
        return supervisor._reconcile_on_host(
            client, "http://core:8080", "vertep", {module.module_id: module},
            {module.module_id: {"signature": "fixture"}},
        )

    refused, = reconcile()
    assert not refused["ready"] and "HTTP 403" in refused["health_error"]
    assert not (tmp_path / apply.MODULE_REQUEST).exists()
    assert supervisor._tokens() == {module.module_id: "old-test-token"}
    client.refuse = False

    pending, = reconcile()
    assert pending["endpoint"] == endpoint and not pending["ready"]
    assert calls == []  # never probe or advertise the old address as ready
    assert (tmp_path / apply.MODULE_REQUEST).is_file()
    assert supervisor._tokens() == {module.module_id: "test-token"}
    state = apply.apply_modules(tmp_path, runner)
    assert state["modules"][module.module_id]["endpoint"] == endpoint
    ready, = reconcile()
    registry = ModuleInstanceRegistry()
    instance, = registry.report_node("vertep", [ready])
    assert instance.reported_ready and instance.endpoint == endpoint
    assert instance.manifest.module_id == "character_engine"
    assert calls == [("stop", module.module_id), ("start", module.module_id), ("probe", endpoint)]


def test_688_gate_checks_both_callers_and_refuses_stale_registry(monkeypatch, tmp_path):
    apply = executor()
    modules = {"brands": {"endpoint": "http://vertep-mod-brands:8080", "database": False}}
    calls = []
    monkeypatch.setattr(apply, "_compose_container", lambda root, name, runner: name)
    def runner(command, **_):
        if ".HostConfig.RestartPolicy.Name" in " ".join(command):
            return SimpleNamespace(returncode=0, stdout="brands unless-stopped")
        if "index .Labels" in " ".join(command) or "index .Config.Labels" in " ".join(command):
            return SimpleNamespace(returncode=0, stdout="brands")
        if command[1] == "inspect":
            return SimpleNamespace(returncode=0, stdout='{"EndpointID":"a","Aliases":["core"]}')
        calls.append(command)
        if command[:3] == ["docker", "exec", "worker"]:
            return SimpleNamespace(returncode=1, stdout="")
        return SimpleNamespace(returncode=0, stdout="")
    with pytest.raises(ValueError, match="worker: Module /health unavailable"):
        apply.reconcile_existing_modules(tmp_path, modules, runner, registry=True)
    assert [cmd[2] for cmd in calls] == ["core", "worker"]
    monkeypatch.setattr(apply, "_module_probe", lambda *args: None)
    def refused(command, **kwargs):
        if command[1] == "exec":
            return SimpleNamespace(returncode=1, stdout="Registry not READY: brands")
        return runner(command, **kwargs)
    with pytest.raises(ValueError, match="Registry not READY: brands"):
        apply.reconcile_existing_modules(tmp_path, modules, refused, registry=True)
    # A rollback restores a CORE that may know no modules of a drained node: probes decide.
    import io
    import sys
    seen = []
    monkeypatch.setattr(apply, "reconcile_existing_modules", lambda root, value, registry: seen.append(registry))
    for extra in ([], ["--skip-registry"]):
        monkeypatch.setattr(sys, "argv", ["apply-deployment", "--root", str(tmp_path), "--reconcile-modules", *extra])
        monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
        apply.main()
    assert seen == [True, False]
    # The updater polls: a module that is still starting is one line and exit 1, not a traceback.
    def waiting(*_, **__):
        raise ValueError("Registry not READY: brands")
    monkeypatch.setattr(apply, "reconcile_existing_modules", waiting)
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    with pytest.raises(SystemExit) as stopped:
        apply.main()
    assert stopped.value.code == "Registry not READY: brands"
    script = (Path(__file__).resolve().parents[1] / "scripts/vertep").read_text()
    assert script.count("--reconcile-modules <<<") == 2 and script.count("--reconcile-modules --skip-registry <<<") == 1


def test_688_real_docker_recreation_reconnects_only_owned_network(monkeypatch, tmp_path):
    import subprocess
    import uuid
    import time
    import shutil
    import os
    if os.getenv("VERTEP_TEST_DOCKER") != "1":
        pytest.skip("set VERTEP_TEST_DOCKER=1 for disposable Docker regression")
    if not shutil.which("docker"):
        pytest.fail("Docker unavailable")
    apply = executor()
    token = "reconcile688-" + uuid.uuid4().hex[:8]
    mid = token
    network = "vertep-mod-" + mid
    core = token + "-core"
    worker = token + "-worker"
    unrelated = token + "-unrelated"
    owned = [core, worker, unrelated, network]
    commands = []
    def run(*args, check=True):
        return subprocess.run(["docker", *args], check=check, capture_output=True, text=True, timeout=60)
    if run("image", "inspect", "python:3.12-alpine", check=False).returncode:
        pytest.fail("local python:3.12-alpine image required")
    def start(name):
        run("run", "-d", "--name", name, "python:3.12-alpine", "sleep", "120")
    def runner(command, **kwargs):
        commands.append(command)
        return subprocess.run(command, **kwargs)
    monkeypatch.setattr(apply, "_compose_container", lambda root, service, runner: {"core":core, "worker":worker}[service])
    server = ("import http.server; "
              "H=type('H',(http.server.BaseHTTPRequestHandler,),"
              "{'do_GET':lambda self:(self.send_response(200),self.end_headers(),self.wfile.write(b'{\"ready\":true}'))}); "
              "http.server.HTTPServer(('0.0.0.0',8080),H).serve_forever()")
    try:
        run("network","create","--label",f"vertep.module={mid}",network)
        run("run","-d","--name",network,"--network",network,"--label",f"vertep.module={mid}",
            "python:3.12-alpine","python","-c",server)
        original_id = run("inspect", "-f", "{{.Id}}", network).stdout.strip()
        assert run("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", network).stdout.strip() == "no"
        for name in (core,worker,unrelated):
            start(name)
        run("network","connect",network,core)  # intentionally missing CORE alias
        modules = {mid:{"endpoint":f"http://{network}:8080","database":False}}
        deadline = time.monotonic()+15
        while True:
            try:
                apply.reconcile_existing_modules(tmp_path,modules,runner)
                break
            except ValueError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(.5)
        assert run("inspect", "-f", "{{.Id}}", network).stdout.strip() == original_id
        assert run("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", network).stdout.strip() == "unless-stopped"
        for name in (core,worker):
            assert network in json.loads(run("inspect",name).stdout)[0]["NetworkSettings"]["Networks"]
        assert "core" in json.loads(run("inspect",core).stdout)[0]["NetworkSettings"]["Networks"][network]["Aliases"]
        assert network not in json.loads(run("inspect",unrelated).stdout)[0]["NetworkSettings"]["Networks"]
        run("rm","-f",core)
        start(core)
        assert network not in json.loads(run("inspect",core).stdout)[0]["NetworkSettings"]["Networks"]
        apply.reconcile_existing_modules(tmp_path,modules,runner)
        before=len(commands)
        apply.reconcile_existing_modules(tmp_path,modules,runner)
        assert not any(cmd[:3]==["docker","network","connect"] for cmd in commands[before:])
        assert not any(cmd[:2] == ["docker", "update"] for cmd in commands[before:])
        run("rm","-f",worker)
        start(worker)
        apply.reconcile_existing_modules(tmp_path,modules,runner)
        run("stop",network)
        with pytest.raises(ValueError,match="Module /health unavailable"):
            apply.reconcile_existing_modules(tmp_path,modules,runner)
    finally:
        for name in owned:
            run("rm","-f",name,check=False)
        run("network","rm",network,check=False)


def test_701_real_docker_restarts_after_unplanned_process_exit_and_removes_intentionally():
    """Only disposable resources; never restart the host's Docker daemon."""
    import os
    import subprocess
    import time
    import uuid
    from worker import application_container as containers

    if os.getenv("VERTEP_TEST_DOCKER") != "1":
        pytest.skip("set VERTEP_TEST_DOCKER=1 for disposable Docker regression")
    module_id = "restart701-" + uuid.uuid4().hex[:8]
    name = containers.resource_name(module_id)

    def docker(*args, check=True):
        return subprocess.run(["docker", *args], check=check, capture_output=True,
                              text=True, timeout=60)

    image = docker("image", "inspect", "python:3.12-alpine", "-f", "{{.Id}}").stdout.strip()
    app = manifest(module_id)
    app.container["image"] = image
    try:
        # Docker's restart manager takes effect after a successful 10s run.
        container_id = containers.start(app, core_url="http://core.invalid",
                                        module_token="test-token", host_port=None,
                                        command=["sh", "-c", "sleep 11; exit 42"])
        policy = docker("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", name)
        assert policy.stdout.strip() == "unless-stopped"
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            details = json.loads(docker("inspect", name).stdout)[0]
            if details["RestartCount"] >= 1 and details["State"]["Running"] and not details["State"]["Restarting"]:
                break
            time.sleep(.5)
        else:
            pytest.fail("Docker did not restart the crashed module")
        assert details["Id"] == container_id
        assert details["HostConfig"]["ReadonlyRootfs"] is True
        assert details["HostConfig"]["CapDrop"] == ["ALL"]
        assert details["Config"]["User"] == "65532:65532"
        assert set(details["NetworkSettings"]["Networks"]) == {name}
        containers.stop(module_id)
        assert docker("inspect", "--type", "container", name, check=False).returncode != 0
        assert docker("volume", "inspect", name + "-data").returncode == 0
    finally:
        containers.stop(module_id)
        docker("network", "rm", name, check=False)
        docker("volume", "rm", name + "-data", check=False)


def test_688_unchanged_plan_requests_only_network_repair(monkeypatch, tmp_path):
    from core.api import system
    monkeypatch.setattr(system, "config_root", lambda: tmp_path)
    monkeypatch.setattr(system, "application_version", lambda: "0.0.6.73")
    monkeypatch.setattr(system, "deployment_services", lambda: {})
    monkeypatch.setattr(system, "create_modular_plan", lambda *args: {"sha256": "same"})
    monkeypatch.setattr(system, "plan_scope", lambda plan: (["core"], ["text"]))
    monkeypatch.setattr(system, "update_status", lambda: {})
    (tmp_path / "deployment-plan.json").write_text('{"sha256":"same"}')
    assert system.request_core_deployment(["text"])["state"] == "UNCHANGED"
    folder = tmp_path / "application-modules"
    folder.mkdir()
    (folder / "state.json").write_text('{"modules":{"brands":{}}}')
    for _ in range(2):
        assert system.request_core_deployment(["text"])["state"] == "UNCHANGED"
        assert (folder / "reconcile-request.json").is_file()
        assert not (tmp_path / "deployment-request.json").exists()


def test_688_host_entrypoint_reconciles_marker_without_redeploy(monkeypatch, tmp_path):
    import sys
    apply = executor()
    folder = tmp_path / "config/application-modules"
    folder.mkdir(parents=True)
    (folder / "reconcile-request.json").touch()
    calls = []
    monkeypatch.setattr(sys, "argv", ["apply-deployment", "--root", str(tmp_path)])
    monkeypatch.setattr(apply, "reattach_modules", lambda root: calls.append(root))
    monkeypatch.setattr(apply, "apply", lambda root: pytest.fail("No full deployment expected"))
    apply.main()
    assert calls == [tmp_path]
    assert not (folder / "reconcile-request.json").exists()
    assert apply.existing_modules(tmp_path) == {}


def test_688_legacy_update_can_repair_during_verification(monkeypatch, tmp_path):
    import sys
    from core.update_lease import local_update_lock
    apply = executor()
    directory = tmp_path / "config/application-modules"
    directory.mkdir(parents=True)
    (directory / "reconcile-request.json").touch()
    update = tmp_path / "config/update"
    update.mkdir()
    (update / "status.json").write_text('{"state":"RUNNING","phase":"VERIFYING","progress":90}')
    calls = []
    monkeypatch.setattr(sys, "argv", ["apply-deployment", "--root", str(tmp_path)])
    monkeypatch.setattr(apply, "reattach_modules", lambda root: calls.append(root))
    monkeypatch.setattr(apply, "apply", lambda root: pytest.fail("No full deployment expected"))
    with local_update_lock(update):
        apply.main()
    assert calls == [tmp_path]
    assert not (directory / "reconcile-request.json").exists()


def test_688_target_core_health_blocks_old_update_on_missing_network(monkeypatch, tmp_path):
    from core.api import observability
    from core import first_run, health_checks
    from core.workflow import runtime
    module = {"module_id":"brands", "endpoint":"http://vertep-mod-brands:8080", "state":"READY"}
    holder = SimpleNamespace(modules=SimpleNamespace(snapshot=lambda: {"instances":[module]}))
    monkeypatch.setattr(runtime,"module_runtime", lambda: holder)
    monkeypatch.setattr(first_run, "config_root", lambda: tmp_path)
    monkeypatch.setattr(observability, "_run_health_checks", lambda _: {"required":["core_api"],"core_api":(True,"local")})
    folder = tmp_path / "application-modules"
    folder.mkdir()
    (folder / "state.json").write_text(json.dumps({"modules":{"brands":{"endpoint":module["endpoint"]}}}))
    monkeypatch.setattr(httpx,"get", lambda *args, **kwargs: httpx.Response(503))
    response=observability.health_ready()
    assert response.status_code == 503
    assert json.loads(response.body)["checks"]["application_modules"][0] is False
    assert (folder / "reconcile-request.json").is_file()
    monkeypatch.setattr(httpx,"get", lambda *args, **kwargs: httpx.Response(200,json={"ready":True}))
    assert observability.health_ready().status_code == 200
    module["state"]="NOT_READY"
    assert observability.health_ready().status_code == 503
