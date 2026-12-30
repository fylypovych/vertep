import base64
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from types import SimpleNamespace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.update_lease import UpdateLease
from core.update_trust import (authorize_release_key, canonical_metadata,
                               validate_root_metadata)


requires_openssl = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="integration signature test requires openssl"
)


def _keypair(private_key: Path, public_key: Path) -> None:
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt",
                    "rsa_keygen_bits:2048", "-out", str(private_key)],
                   check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout",
                    "-out", str(public_key)], check=True, capture_output=True)


def _sign(document: dict, private_key: Path, output: Path) -> str:
    message = output.with_suffix(".json")
    message.write_bytes(canonical_metadata(document))
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(private_key),
                    "-out", str(output), str(message)], check=True, capture_output=True)
    return base64.b64encode(output.read_bytes()).decode()


@requires_openssl
def test_root_metadata_threshold_rotation_and_release_authorization(tmp_path):
    roots, releases = tmp_path / "roots", tmp_path / "releases"
    roots.mkdir()
    releases.mkdir()
    root_private = tmp_path / "root-private.pem"
    release_private = tmp_path / "release-private.pem"
    _keypair(root_private, roots / "root-1.pem")
    _keypair(release_private, releases / "release-2026.pem")
    metadata = {
        "version": 4,
        "expires_at": "2027-01-01T00:00:00Z",
        "threshold": 1,
        "release_keys": {
            "release-2026": {
                "sha256": hashlib.sha256((releases / "release-2026.pem").read_bytes()).hexdigest(),
                "channels": ["stable"],
                "revoked": False,
            }
        },
    }
    metadata["signatures"] = [{
        "key_id": "root-1",
        "signature": _sign(metadata, root_private, tmp_path / "root.sig"),
    }]
    validated = validate_root_metadata(
        metadata, roots, trusted_version=3,
        now=datetime(2026, 8, 26, tzinfo=timezone.utc),
    )
    assert authorize_release_key(
        {"key_id": "release-2026"}, validated, releases, "stable"
    ) == releases / "release-2026.pem"
    with pytest.raises(RuntimeError, match="rollback"):
        validate_root_metadata(metadata, roots, trusted_version=5,
                               now=datetime(2026, 8, 26, tzinfo=timezone.utc))
    with pytest.raises(RuntimeError, match="equivocates"):
        validate_root_metadata(metadata, roots, trusted_version=4,
                               trusted_sha256="0" * 64,
                               now=datetime(2026, 8, 26, tzinfo=timezone.utc))
    validated["release_keys"]["release-2026"]["revoked"] = True
    with pytest.raises(RuntimeError, match="revoked"):
        authorize_release_key({"key_id": "release-2026"}, validated, releases, "stable")


def test_update_lease_fences_a_second_agent(tmp_path):
    with UpdateLease(tmp_path, "first"):
        lock = json.loads((tmp_path / "update.lock").read_text())
        assert lock["operation_id"] == "first"
        with pytest.raises(RuntimeError, match="holds the update lease"):
            with UpdateLease(tmp_path, "second"):
                pass
    # Released on exit: the next agent takes the lease and owns the record.
    with UpdateLease(tmp_path, "third") as lease:
        assert json.loads((tmp_path / "update.lock").read_text())["operation_id"] == "third"
        lease.assert_current()


def test_update_lease_uses_postgres_epoch_fence(monkeypatch, tmp_path):
    calls = []

    class Cursor:
        def __init__(self, row=None):
            self.row = row
        def fetchone(self):
            return self.row

    class Connection:
        def execute(self, query, params=()):
            calls.append((" ".join(query.split()), params))
            if "pg_try_advisory_lock" in query:
                return Cursor((True,))
            if "RETURNING epoch" in query:
                return Cursor((7,))
            return Cursor()
        def close(self):
            calls.append(("close", ()))

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(
        connect=lambda *args, **kwargs: Connection()))
    with UpdateLease(tmp_path, "distributed") as lease:
        assert lease.fence_epoch == 7
        assert json.loads((tmp_path / "update.lock").read_text())["fence_epoch"] == 7
    assert any("pg_advisory_unlock" in query for query, _ in calls)


def test_host_update_uses_primary_postgres_network(monkeypatch, tmp_path):
    from core import rolling_update, update_lease

    (tmp_path / "docker-compose.yml").touch()
    monkeypatch.setenv("VERTEP_ROOT", str(tmp_path))
    monkeypatch.setenv("SYSTEM_STATE_BACKEND", "postgres")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("UPDATE_DATABASE_URL", "postgresql://vertep:fixture@127.0.0.1:5432/vertep")
    commands = []

    def docker(command, **kwargs):
        commands.append(command)
        if command[-3:] == ["ps", "-q", "postgres"]:
            return "postgres-container\n"
        assert command == ["docker", "inspect", "--type", "container", "postgres-container"]
        return json.dumps([{
            "Config": {"Labels": {"com.docker.compose.project": "vertep"}},
            "NetworkSettings": {"Networks": {
                "vertep-mod-brands": {"IPAddress": "172.19.0.2"},
                "vertep_default": {"IPAddress": "172.18.0.2"},
            }},
        }])

    monkeypatch.setattr(update_lease.subprocess, "check_output", docker)
    assert update_lease.update_database_url() == "postgresql://vertep:fixture@172.18.0.2:5432/vertep"
    assert len(commands) == 2
    assert rolling_update._database_url() == "postgresql://vertep:fixture@172.18.0.2:5432/vertep"
    assert len(commands) == 4

    monkeypatch.setenv("UPDATE_DATABASE_URL", "postgresql://vertep:fixture@db.example:5432/vertep")
    assert update_lease.update_database_url() == "postgresql://vertep:fixture@db.example:5432/vertep"
    assert rolling_update._database_url() == "postgresql://vertep:fixture@db.example:5432/vertep"
    monkeypatch.setenv("DATABASE_URL", "postgresql://vertep:fixture@postgres:5432/vertep")
    assert rolling_update._database_url() == "postgresql://vertep:fixture@postgres:5432/vertep"
    assert len(commands) == 4


def test_a_lost_lease_database_does_not_mask_the_outcome_or_keep_the_local_lock(monkeypatch, tmp_path):
    """#401 F2: when PostgreSQL is gone, releasing the session lock cannot run (the lock
    died with the connection). Leaving the lease must not raise over the operation's own
    outcome and must still release the local lock for the next operation."""
    class Cursor:
        def __init__(self, row=None):
            self.row = row
        def fetchone(self):
            return self.row

    class Connection:
        lost = False
        def execute(self, query, params=()):
            if self.lost:
                raise ConnectionError("the connection is closed")
            if "pg_try_advisory_lock" in query:
                return Cursor((True,))
            if "RETURNING epoch" in query:
                return Cursor((3,))
            return Cursor()
        def close(self):
            pass

    connection = Connection()
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(
        connect=lambda *args, **kwargs: connection))
    with pytest.raises(RuntimeError, match="update fence is unavailable"):
        with UpdateLease(tmp_path, "first") as lease:
            connection.lost = True
            lease.assert_current()
    connection.lost = False
    with UpdateLease(tmp_path, "second") as lease:
        assert lease.fence_epoch == 3


class _FenceDatabase:
    """The update_fences row and advisory lock as PostgreSQL connections see them."""
    def __init__(self):
        self.row, self.online, self.locked, self.connections = [0, ""], True, False, []

    def connect(self, *_args, **_kwargs):
        if not self.online:
            raise ConnectionError("PostgreSQL is starting")
        connection = SimpleNamespace(alive=True)

        def execute(query, params=()):
            if not connection.alive:
                raise ConnectionError("the connection is closed")
            result = None
            if "pg_try_advisory_lock" in query:
                result, self.locked = (not self.locked,), True
            elif "RETURNING epoch" in query:
                self.row = [self.row[0] + 1, params[0]]
                result = (self.row[0],)
            elif query.startswith("SELECT epoch"):
                result = tuple(self.row)
            elif "INSERT INTO update_fences" in query:
                self.row = list(params[:2])
            return SimpleNamespace(fetchone=lambda: result)
        connection.execute = execute
        connection.close = lambda: setattr(connection, "alive", False)
        self.connections.append(connection)
        return connection

    def restart(self):
        for connection in self.connections:
            connection.alive = False
        self.locked = False


@pytest.fixture
def fence_database(monkeypatch):
    database = _FenceDatabase()
    monkeypatch.delenv("UPDATE_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=database.connect))
    return database


def test_update_lease_survives_only_an_announced_database_replacement(fence_database, tmp_path):
    fence_database.row = [6, "earlier"]
    with UpdateLease(tmp_path, "update") as lease:
        lease.handover_path.write_text("replacing\n")
        fence_database.restart()
        fence_database.online = False
        lease.assert_current()
        fence_database.online = True
        lease.handover_path.write_text("ready\n")
        fence_database.row = [5, "older copy restored by rollback"]
        lease.assert_current()
        assert not lease.handover_path.exists() and fence_database.locked
        assert fence_database.row == [7, "update"]
        lease.assert_current()
        fence_database.restart()
        with pytest.raises(RuntimeError, match="fence is unavailable"):
            lease.assert_current()


@pytest.mark.parametrize("state", ["replacing", "ready"])
def test_update_lease_stops_when_another_agent_took_over_during_the_replacement(
        fence_database, tmp_path, state):
    with UpdateLease(tmp_path, "update") as lease:
        lease.handover_path.write_text(state)
        fence_database.restart()
        fence_database.row, fence_database.locked = [lease.fence_epoch + 1, "other"], True
        for _ in range(2):
            with pytest.raises(RuntimeError, match="fence was lost"):
                lease.assert_current()
        fence_database.locked = False  # the other agent finished meanwhile
        lease.handover_path.write_text("ready")
        with pytest.raises(RuntimeError, match="fence was lost"):
            lease.assert_current()
    assert not lease.handover_path.exists()


def test_audit_log_is_hash_chained(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "update_agent", Path(__file__).parents[1] / "scripts" / "update-agent.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    module.append_audit(tmp_path, {"operation_id": "a", "phase": "CHECKING"})
    module.append_audit(tmp_path, {"operation_id": "a", "phase": "UPDATING"})
    first, second = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert first["previous_hash"] == "0" * 64
    assert second["previous_hash"] == first["event_hash"]
    first["phase"] = "TAMPERED"
    (tmp_path / "audit.jsonl").write_text(
        json.dumps(first) + "\n" + json.dumps(second) + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="hash chain"):
        module.append_audit(tmp_path, {"operation_id": "a", "phase": "NORMAL"})


def test_rollback_contract_verifies_backup_and_restores_database():
    script = (Path(__file__).parents[1] / "scripts" / "vertep").read_text(encoding="utf-8")
    assert "sha256sum -c SHA256SUMS" in script
    assert "database-restore-required" in script
    assert "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" in script
    assert 'release-layout.py" prepare' in script
    assert 'release-layout.py" activate' in script
    assert 'release-layout.py" rollback' in script
    assert 'cp -a "$payload"/. "$ROOT"/' not in script


def test_bootstrap_installs_only_checksum_verified_host_update_executor():
    bootstrap = (Path(__file__).parents[1] / "bootstrap.sh").read_text()
    for artifact in ("update-agent.py", "vertep", "safe-extract.py", "release-layout.py",
                     "vertep-update.service", "vertep-update.path"):
        assert f'.files["{artifact}"].sha256' in bootstrap or 'unit_sha=$(jq' in bootstrap
    assert 'sha256sum -c -' in bootstrap
    assert 'systemctl enable --no-reload --now vertep-update.path vertep-update.timer' in bootstrap
    assert 'systemctl enable --no-reload vertep-startup-recovery.service' in bootstrap
    assert 'vertep-watchdog.timer vertep-startup-recovery.service' not in bootstrap
    assert "SETUP_TOKEN_EXPIRES_AT=" in bootstrap
    assert '.schema == 2 and .product == "vertep"' in bootstrap
    assert '.deployment == $inventory[0]' in bootstrap
    assert '.roles.catalog_sha256' not in bootstrap
    assert 'release-sbom.cdx.json' in bootstrap
    assert 'resolved_image(){' in bootstrap
    assert 'monitoring/grafana/dashboards/fleet.json' in bootstrap
    assert "python3-psycopg" in bootstrap
    assert "Pending update superseded by bootstrap" in bootstrap


def test_bootstrap_defers_background_runtime_writers_until_health_is_recorded():
    bootstrap = (Path(__file__).parents[1] / "bootstrap.sh").read_text()
    stop = bootstrap.index('systemctl stop "$trigger"')
    check = '\ncheck_bootstrap_executors\n'
    guard = bootstrap.index(check)
    post_stop_guard = bootstrap.index(check, stop)
    start = bootstrap.index('"${compose[@]}" up -d --remove-orphans')
    inventory = bootstrap.index('chmod 0600 "$INSTALL_ROOT/config/runtime-inventory.json"')
    resume = bootstrap.index('systemctl enable --no-reload --now vertep-update.path vertep-update.timer')
    capability_gate = bootstrap.index('systemctl show --property=Version --value')
    assert capability_gate < guard < stop < post_stop_guard < start < inventory < resume
    assert bootstrap.count('systemctl enable --no-reload --now vertep-update.path') == 1
    assert 'active|activating|deactivating|reloading)' in bootstrap


def test_bootstrap_preflight_and_text_model_provisioning_contract():
    bootstrap = (Path(__file__).parents[1] / "bootstrap.sh").read_text()
    assert "getent ahosts" in bootstrap
    assert "NTPSynchronized" in bootstrap
    assert "TCP port 8443 is already in use" in bootstrap
    assert "unsupported /opt filesystem" in bootstrap
    deployment = (Path(__file__).parents[1] / "scripts/apply-deployment.py").read_text()
    assert '"ollama", "pull", model' in deployment
    assert "vertep-deployment.path" in bootstrap
    assert "database migration did not complete successfully" in bootstrap
    assert '"${compose[@]}" wait migrate' not in bootstrap
    assert 'progress "Waiting for runtime health checks"' in bootstrap
    assert 'next_health_report=$((SECONDS+30))' in bootstrap
    assert 'required_services_healthy(){' in bootstrap
    assert 'for service in "${selected_services[@]}"' in bootstrap
    assert '[[ $service == migrate ]] && continue' in bootstrap
    assert 'ps --services --filter status=running | wc -l' not in bootstrap
    assert "'.[$kind].services[]'" not in bootstrap  # no legacy bundle fallback
    assert "'.deployment.modules[$module][]'" in bootstrap
    assert 'has($service)' in bootstrap  # signed service inventory
    assert "^[0-9a-f]{12}_vertep-" in bootstrap
    assert 'docker rm -f "$stale_id"' in bootstrap
    recovery_unit = (Path(__file__).parents[1] / "installer/vertep-startup-recovery.service").read_text()
    assert "[Install]" in recovery_unit
    assert "WantedBy=multi-user.target" in recovery_unit


def test_bootstrap_resume_preserves_installation_identity_and_mutable_state():
    bootstrap = (Path(__file__).parents[1] / "bootstrap.sh").read_text()
    assert 'existing_secret "$INSTALL_ROOT/config/postgres.password" POSTGRES_PASSWORD' in bootstrap
    assert 'existing_secret "$INSTALL_ROOT/config/redis.password" REDIS_PASSWORD' in bootstrap
    assert 'existing_secret "$INSTALL_ROOT/config/secret-store.passphrase"' in bootstrap
    assert '[[ -s "$INSTALL_ROOT/config/postgres.password" ]]' in bootstrap
    assert '[[ ! -f "$INSTALL_ROOT/config/secrets.enc.json"' in bootstrap
    assert '[[ ! -f "$INSTALL_ROOT/config/deployment-plan.json" ]]' in bootstrap
    assert 'existing TLS certificate/key pair is incomplete' in bootstrap
    assert 'existing node CA certificate/key pair is incomplete' in bootstrap
    assert 'chmod -R u+rX,g+rX,o-rwx "$bundle_root"' in bootstrap
    assert 'chmod -R u+rX,g+rX,o-rwx "$INSTALL_ROOT"' not in bootstrap
    assert 'docker volume inspect vertep_postgres-data' in bootstrap
    assert 'existing PostgreSQL data volume found but its password is unavailable' in bootstrap


def test_bootstrap_resume_updates_managed_env_and_preserves_unknown_settings():
    bootstrap = (Path(__file__).parents[1] / "bootstrap.sh").read_text()
    assert 'existing_env_tmp=$(mktemp)' in bootstrap
    assert 'managed_keys = {line.split("=", 1)[0]' in bootstrap
    assert 'line.split("=", 1)[0] in managed_keys' in bootstrap
    assert 'mv -f "$env_tmp" "$INSTALL_ROOT/.env"' in bootstrap
    assert 'applied_plan="$INSTALL_ROOT/config/deployment-plan.json"' in bootstrap
    assert 'existing_web_domain=$(env_value WEB_DOMAIN)' in bootstrap
    assert 'installation_complete=true' in bootstrap
    assert 'ln -sfn "$INSTALL_ROOT/scripts/vertep" /usr/local/bin/vertep' in bootstrap
    assert "'.version = $version | .runtime = $runtime[0]'" in bootstrap


def test_signed_update_switches_runtime_images_and_host_executors():
    command = (Path(__file__).parents[1] / "scripts/vertep").read_text(encoding="utf-8")
    runtime = (Path(__file__).parents[1] / "scripts/build-runtime-bundle.py").read_text()
    workflow = (Path(__file__).parents[1] / ".github/workflows/release.yml").read_text()
    assert 'python3 "$release_root/scripts/update-runtime-env.py"' in command
    assert '"$ROOT/.env" "$release_root/manifest.json" "$target_version"' in command
    assert '[[ ! -f "$backup/.env" ]] || cp -a "$backup/.env" "$ROOT/.env"' in command
    assert 'sync_host_runtime "$release_root"' in command
    updater = (Path(__file__).parents[1] / "scripts/update-runtime-env.py").read_text(encoding="utf-8")
    assert 'sync_deployment_catalog(*args.sync_host_worker)' in updater
    assert '_write_host_file(root / CATALOG, data)' in updater
    assert '"$ROOT/scripts/host-launcher.py" --sync "$ROOT" "$release_root"' in command
    assert '[[ -f "$release_root/config/node_roles.json" &&' not in command
    assert 'ln -sfn "$ROOT/scripts/vertep" /usr/local/bin/vertep' not in command
    assert "X-Vertep-Internal-Key" in command
    assert "cleanup_stale_compose_replacements" in command
    assert command.index("cleanup_stale_compose_replacements", command.index("apply-update)")) < command.index('compose_with_progress up -d --no-deps postgres redis')
    assert 'up -d --force-recreate --no-deps --remove-orphans' in command
    assert command.count('source "$ROOT/.env"') >= 3
    assert '--exclude=releases' in command and '--exclude=current' in command
    assert '"update-runtime-env.py"' in runtime
    assert "scripts/build-update-manifest.py" in workflow
    assert '"update-manifest-$version.json"' in workflow


def test_update_service_can_replace_only_managed_unit_files():
    unit = (Path(__file__).parents[1] / "installer" / "vertep-update.service").read_text()
    assert "ProtectSystem=strict" in unit
    assert "ReadWritePaths=@VERTEP_ROOT@ /vertep_share /etc/systemd/system" in unit
    assert "/usr/local" not in unit

# ── recover_if_interrupted: unreadable status.json + evidence detection ────


def _load_agent():
    spec = importlib.util.spec_from_file_location(
        "update_agent", Path(__file__).parents[1] / "scripts" / "update-agent.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def _write_apply_transaction(state_dir):
    (state_dir / "apply-transaction.json").write_text(json.dumps({
        "phase": "APPLY", "request_id": "a" * 32, "target_version": "0.0.5.62"
    }), encoding="utf-8")


def test_interrupted_update_recovery_after_restart_rolls_back(tmp_path, monkeypatch):
    """A process restart with an in-flight apply rolls back the interrupted
    mutation under the live lease and reports ROLLED_BACK, not RUNNING forever."""
    agent = _load_agent()
    monkeypatch.setattr(agent, "verify_restored_release", lambda: None)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "status.json").write_text(json.dumps({
        "state": "RUNNING", "phase": "UPDATING", "request_id": "a" * 32,
        "log": []}), encoding="utf-8")
    _write_apply_transaction(state_dir)
    commands = []
    monkeypatch.setattr(agent, "run_fenced",
                        lambda cmd, *_args, **_kw: commands.append(cmd) or "")
    assert agent.recover_if_interrupted(tmp_path / "root", state_dir)
    assert commands[0][-3:] == ["verify-update-recovery", "a" * 32, "0.0.5.62"]
    assert commands[1][-1] == "rollback"
    assert not (state_dir / "apply-transaction.json").exists()
    status = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "ROLLED_BACK"

def test_recovery_ignores_audit_and_queued_request(tmp_path, monkeypatch):
    agent = _load_agent()
    monkeypatch.setattr(agent, "run_fenced", lambda *a, **k: pytest.fail("unexpected recovery"))
    agent.append_audit(tmp_path, {"operation_id": "test", "phase": "UPDATING"})
    (tmp_path / "requests").mkdir()
    (tmp_path / "requests" / "queued.json").write_text('{"action":"update"}')
    (tmp_path / "status.json").write_bytes(b"{truncated")
    assert not agent.recover_if_interrupted(tmp_path, tmp_path)
    assert (tmp_path / "status.json").read_bytes() == b"{truncated"


def test_recovery_rejects_unverified_snapshot(tmp_path, monkeypatch):
    agent = _load_agent()
    _write_apply_transaction(tmp_path)
    commands = []
    def verify(cmd, *_args, **_kwargs):
        commands.append(cmd)
        raise RuntimeError("snapshot operation-id mismatch")
    monkeypatch.setattr(agent, "run_fenced", verify)
    assert not agent.recover_if_interrupted(tmp_path, tmp_path)
    assert len(commands) == 1 and commands[0][-3] == "verify-update-recovery"


@pytest.mark.parametrize("failing", ["verify-update-recovery", "rollback"])
def test_agent_that_cannot_roll_back_leaves_the_decision_to_the_administrator(tmp_path, monkeypatch, failing):
    from core.system_state import get_system_state, set_system_state
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    set_system_state("RECOVERING", "administrator asked", "a" * 32)
    _write_apply_transaction(tmp_path)
    (tmp_path / "requests").mkdir()
    wake = tmp_path / "requests" / f"{'b' * 32}.json"
    wake.write_text(json.dumps({"request_id": "b" * 32, "action": "check"}))
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/vertep").write_text("")

    def run(cmd, *_args, **_kwargs):
        if failing in cmd:
            raise RuntimeError("no usable copy")
        return ""
    monkeypatch.setattr(agent, "run_fenced", run)
    processed = []
    monkeypatch.setattr(agent, "process_request", lambda *a, **k: processed.append(a) or True)
    monkeypatch.setattr(agent, "drain_is_coordinated_elsewhere", lambda: False)
    monkeypatch.setenv("VERTEP_ROOT", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["agent", "--root", str(tmp_path), "--state-dir", str(tmp_path)])
    if failing == "rollback":
        with pytest.raises(RuntimeError, match="no usable copy"):
            agent.main()
        assert not wake.exists()  # systemd would start the failed rollback again
    else:
        with pytest.raises(SystemExit) as failure:
            agent.main()
        assert failure.value.code == 1
        assert not processed
        assert not wake.exists()
    assert json.loads((tmp_path / "apply-transaction.json").read_text())["rollback_failed"] == "no usable copy"
    assert get_system_state()["state"] == "EMERGENCY"


def test_recover_if_interrupted_unreadable_status_with_evidence(tmp_path, monkeypatch):
    """Only a verified apply transaction can recover an unreadable status."""
    agent = _load_agent()
    request_id = "a" * 32
    _write_apply_transaction(tmp_path)
    (tmp_path / "status.json").write_bytes(b"{truncated")
    commands = []
    monkeypatch.setattr(agent, "verify_restored_release", lambda: None)
    monkeypatch.setattr(agent, "run_fenced",
                        lambda cmd, *_args, **_kwargs: commands.append(cmd) or "")

    assert agent.recover_if_interrupted(tmp_path / "root", tmp_path)
    assert len(commands) == 2
    assert commands[0][-3:] == ["verify-update-recovery", request_id, "0.0.5.62"]
    assert commands[1][-1] == "rollback"
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert (status["request_id"], status["target_version"], status["state"], status["phase"]) == (
        request_id, "0.0.5.62", "ROLLED_BACK", "NORMAL")
    assert not (tmp_path / "apply-transaction.json").exists()


def test_recover_if_interrupted_unreadable_status_no_evidence(tmp_path, monkeypatch):
    """When status.json is unreadable AND there's no evidence, stay silent."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    (tmp_path / "status.json").write_bytes(b"not json")
    agent.recover_if_interrupted(Path("/nonexistent"), tmp_path)
    assert (tmp_path / "status.json").read_bytes() == b"not json"


# ── Worker restart consumer trigger ────────────────────────────────────────


def test_worker_restart_triggers_local_update(tmp_path, monkeypatch):
    """When CORE sets desired_state=RESTARTING, Worker must call request_local_update(action='restart')."""
    source = (Path(__file__).parents[1] / "worker" / "service.py").read_text(encoding="utf-8")
    assert 'request_local_update(update_target or "current", action="restart",' in source
    assert "request_id=restart_operation_id" in source


# ── Fault-injection: concurrent update requests ────────────────────────────


def test_update_lease_stale_lock_acquired_after_timeout(tmp_path):
    """A stale lock with expired TTL can be forcefully acquired."""
    import time as _time
    lock_path = tmp_path / "update.lock"
    stale_lock = {"operation_id": "stale-agent", "acquired_at": (_time.time() - 7200),
                  "ttl_seconds": 3600, "fence_epoch": 0}
    lock_path.write_text(json.dumps(stale_lock), encoding="utf-8")
    with UpdateLease(tmp_path, "new-agent") as lease:
        assert lease.operation_id == "new-agent"


# ── Fault-injection: corrupt audit chain ───────────────────────────────────


def test_audit_log_detects_truncated_entries(tmp_path):
    """Truncated or missing entries in audit log are detected."""
    agent = _load_agent()
    agent.append_audit(tmp_path, {"operation_id": "y", "phase": "CHECKING"})
    # Write a truncated line
    with open(tmp_path / "audit.jsonl", "a", encoding="utf-8") as f:
        f.write('{"operation_id":"y","phase":"U')
    with pytest.raises((RuntimeError, json.JSONDecodeError)):
        agent.append_audit(tmp_path, {"operation_id": "y", "phase": "NORMAL"})


# ── Fault-injection: status.json corruption ────────────────────────────────


def test_recover_handles_empty_status_json(tmp_path, monkeypatch):
    """Empty status.json should be handled gracefully during recovery."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    (tmp_path / "status.json").write_text("{}", encoding="utf-8")
    agent.recover_if_interrupted(Path("/nonexistent"), tmp_path)
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status.get("phase") in {"NORMAL", "RECOVERING", None}


def test_recover_handles_status_with_missing_fields(tmp_path, monkeypatch):
    """Status.json missing required fields should not crash recovery."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    (tmp_path / "status.json").write_text(
        json.dumps({"state": "RUNNING"}), encoding="utf-8")
    agent.recover_if_interrupted(Path("/nonexistent"), tmp_path)
    # Should not raise; status may be updated or left as-is
    assert (tmp_path / "status.json").exists()


def test_recover_preserves_existing正常的_status(tmp_path, monkeypatch):
    """A NORMAL status without evidence should not be overwritten."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    normal_status = {"state": "IDLE", "phase": "NORMAL", "progress": 100,
                     "message": "All good", "updated_at": "2026-01-01T00:00:00Z"}
    (tmp_path / "status.json").write_text(
        json.dumps(normal_status), encoding="utf-8")
    agent.recover_if_interrupted(Path("/nonexistent"), tmp_path)
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["phase"] == "NORMAL"


# ── Fault-injection: disk-full / fsync ─────────────────────────────────────


def test_atomic_json_raises_on_fsync_failure(tmp_path):
    """atomic_json propagates OSError when fsync fails (disk full)."""
    agent = _load_agent()
    target = tmp_path / "status.json"
    import os as _os
    original_fsync = _os.fsync

    def failing_fsync(fd):
        raise OSError(28, "No space left on device")
    _os.fsync = failing_fsync
    try:
        with pytest.raises(OSError, match="No space left on device"):
            agent.atomic_json(target, {"test": "data"})
    finally:
        _os.fsync = original_fsync


def test_append_audit_wraps_fsync_error(tmp_path):
    """append_audit raises when fsync fails during audit write."""
    agent = _load_agent()
    import os as _os
    original_fsync = _os.fsync
    fsync_called = [False]

    def failing_fsync(fd):
        fsync_called[0] = True
        raise OSError(28, "No space left on device")
    _os.fsync = failing_fsync
    try:
        with pytest.raises(OSError):
            agent.append_audit(tmp_path, {"operation_id": "disk-full", "phase": "CHECKING"})
        assert fsync_called[0], "fsync should have been called before OSError"
    finally:
        _os.fsync = original_fsync


# ── Fault-injection: drain / admission ─────────────────────────────────────


def test_wait_for_drain_polls_readiness(tmp_path, monkeypatch):
    """wait_for_drain polls /api/system/update/readiness until ready=True."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("UPDATE_DRAIN_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("UPDATE_DRAIN_POLL_SECONDS", "0.01")
    call_count = [0]

    drains = []

    def fake_core_json(path, method="GET"):
        if method == "POST":
            drains.append(path)
            return {}
        call_count[0] += 1
        if call_count[0] >= 3:
            return {"ready": True, "workers_drained": 2}
        return {"ready": False, "workers_drained": 0}
    monkeypatch.setattr(agent, "core_json", fake_core_json)
    state = {"state": "RUNNING", "phase": "CHECKING", "log": []}

    class Lease:
        def assert_current(self):
            return None
    agent.wait_for_drain(tmp_path, state, Lease())
    assert call_count[0] >= 3
    assert drains and set(drains) == {"/api/system/update/drain"}
    assert state["readiness"]["ready"] is True


def test_wait_for_drain_timeout_raises(tmp_path, monkeypatch):
    """wait_for_drain raises RuntimeError when drain times out."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("UPDATE_DRAIN_TIMEOUT_SECONDS", "0")
    monkeypatch.setenv("UPDATE_DRAIN_POLL_SECONDS", "0.01")
    monkeypatch.setattr(agent, "core_json", lambda path: {"ready": False})
    state = {"state": "RUNNING", "phase": "CHECKING", "log": []}

    class Lease:
        def assert_current(self):
            return None
    with pytest.raises(RuntimeError, match="Timed out"):
        agent.wait_for_drain(tmp_path, state, Lease())


def test_wait_for_drain_blocks_on_cancel_fence(tmp_path, monkeypatch):
    """wait_for_drain refuses to continue once a cancel fence appears, before polling CORE."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_DRAIN_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("UPDATE_DRAIN_POLL_SECONDS", "0.01")
    (tmp_path / "cancel-fence.json").write_text(
        json.dumps({"operation_id": "a" * 32}), encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(agent, "core_json", lambda path: calls.append(path) or {"ready": True})

    class Lease:
        def assert_current(self):
            return None
    state = {"state": "RUNNING", "phase": "CHECKING", "log": []}
    with pytest.raises(RuntimeError, match="Mutation blocked"):
        agent.wait_for_drain(tmp_path, state, Lease())
    assert not calls


class _LiveLease:
    def __init__(self):
        self.calls = 0

    def assert_current(self):
        self.calls += 1
        return None


def test_run_fenced_stops_apply_and_delayed_side_effect_on_cancel_fence(tmp_path, monkeypatch):
    """A cancel fence appearing mid-apply must abort the privileged command, not
    merely raise in the caller: the delayed host side effect must never land."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_FENCE_CHECK_SECONDS", "0.01")
    monkeypatch.setenv("UPDATE_FENCE_KILL_TIMEOUT", "5")
    marker = tmp_path / "side-effect.txt"
    fence = tmp_path / "cancel-fence.json"
    # The command writes the cancel fence, then (if still alive) applies its
    # privileged side effect 0.4s later.  The watchdog must kill it first.
    script = (
        "import json, sys, time\n"
        "open(sys.argv[1], 'w').write(json.dumps({'operation_id': 'a' * 32}))\n"
        "time.sleep(3.0)\n"
        "open(sys.argv[2], 'w').write('applied')\n"
    )
    with pytest.raises(RuntimeError, match="Mutation blocked"):
        agent.run_fenced([sys.executable, "-c", script, str(fence), str(marker)],
                         tmp_path, tmp_path, _LiveLease())
    assert not marker.exists(), "killed mutation still produced its delayed side effect"


def test_run_fenced_stops_apply_on_lost_lease(tmp_path, monkeypatch):
    """A lost/superseded distributed lease must stop a running apply, not just
    surface an exception while the privileged command keeps mutating the host."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_FENCE_CHECK_SECONDS", "0.01")
    monkeypatch.setenv("UPDATE_FENCE_KILL_TIMEOUT", "5")
    marker = tmp_path / "side-effect.txt"
    script = (
        "import sys, time\n"
        "time.sleep(3.0)\n"
        "open(sys.argv[1], 'w').write('applied')\n"
    )

    class LostLease:
        def assert_current(self):
            raise RuntimeError(
                "Mutation blocked: the distributed update fence was lost")
    with pytest.raises(RuntimeError, match="fence was lost"):
        agent.run_fenced([sys.executable, "-c", script, str(marker)],
                         tmp_path, tmp_path, LostLease())
    assert not marker.exists(), "apply survived lease loss"


def test_run_fenced_stops_apply_when_fence_check_unavailable(tmp_path, monkeypatch):
    """If the fence store is unavailable mid-apply the mutation must fail closed
    and be killed rather than left running unfenced."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_FENCE_CHECK_SECONDS", "0.01")
    monkeypatch.setenv("UPDATE_FENCE_KILL_TIMEOUT", "5")
    marker = tmp_path / "side-effect.txt"
    script = (
        "import sys, time\n"
        "time.sleep(3.0)\n"
        "open(sys.argv[1], 'w').write('applied')\n"
    )

    class UnavailableLease:
        def assert_current(self):
            raise RuntimeError("Mutation blocked: update fence store is unavailable")
    with pytest.raises(RuntimeError, match="fence store is unavailable"):
        agent.run_fenced([sys.executable, "-c", script, str(marker)],
                         tmp_path, tmp_path, UnavailableLease())
    assert not marker.exists(), "apply ran on while its fence was unavailable"


def test_run_fenced_kills_child_processes_of_apply(tmp_path, monkeypatch):
    """The privileged apply starts children (docker/DB work); a fence must kill
    the whole tree, so a grandchild's delayed side effect cannot land."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_FENCE_CHECK_SECONDS", "0.01")
    monkeypatch.setenv("UPDATE_FENCE_KILL_TIMEOUT", "5")
    marker = tmp_path / "child-side-effect.txt"
    fence = tmp_path / "cancel-fence.json"
    child = (
        "import sys, time\n"
        "time.sleep(3.0)\n"
        "open(sys.argv[1], 'w').write('child-applied')\n"
    )
    parent = (
        "import json, subprocess, sys, time\n"
        "open(sys.argv[1], 'w').write(json.dumps({'operation_id': 'a' * 32}))\n"
        "subprocess.Popen([sys.executable, '-c', sys.argv[3], sys.argv[2]])\n"
        "time.sleep(3.5)\n"
    )
    with pytest.raises(RuntimeError, match="Mutation blocked"):
        agent.run_fenced(
            [sys.executable, "-c", parent, str(fence), str(marker), child],
            tmp_path, tmp_path, _LiveLease())
    # Give any surviving orphan time to write its delayed side effect.
    import time as _time
    _time.sleep(3.5)
    assert not marker.exists(), "child of killed apply survived the fence"


def test_run_fenced_pre_mutation_guard_blocks_before_spawning(tmp_path, monkeypatch):
    """A fence already present before apply must prevent the privileged command
    from starting at all (pre-mutation guard)."""
    agent = _load_agent()
    marker = tmp_path / "started.txt"
    fence = tmp_path / "cancel-fence.json"
    fence.write_text(json.dumps({"operation_id": "a" * 32}), encoding="utf-8")
    script = "import sys\nopen(sys.argv[1], 'w').write('started')\n"
    with pytest.raises(RuntimeError, match="Mutation blocked"):
        agent.run_fenced([sys.executable, "-c", script, str(marker)],
                         tmp_path, tmp_path, _LiveLease())
    assert not marker.exists(), "guarded command was still spawned"


def test_run_fenced_returns_output_on_success(tmp_path, monkeypatch):
    """The fenced happy path still returns the command output."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_FENCE_CHECK_SECONDS", "0.01")
    script = "print('applied-ok')\n"
    output = agent.run_fenced([sys.executable, "-c", script],
                              tmp_path, tmp_path, _LiveLease())
    assert "applied-ok" in output


def test_recover_blocks_on_cancel_fence(tmp_path, monkeypatch):
    """Recovery after an interrupted update must not roll back through a cancel fence."""
    agent = _load_agent()
    (tmp_path / "status.json").write_text(
        json.dumps({"state": "RUNNING", "phase": "UPDATING",
                    "request_id": "a" * 32, "log": []}), encoding="utf-8")
    _write_apply_transaction(tmp_path)
    (tmp_path / "cancel-fence.json").write_text(
        json.dumps({"operation_id": "a" * 32}), encoding="utf-8")
    attempts: list = []
    monkeypatch.setattr(agent, "_attempt_rollback",
                        lambda *args, **kwargs: attempts.append(args))
    with pytest.raises(RuntimeError, match="Mutation blocked"):
        agent.recover_if_interrupted(Path("/nonexistent"), tmp_path)
    assert not attempts
    # A blocked recovery did not run, so it must not claim RECOVERING either (#401 F2).
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["phase"] == "UPDATING"


# ── Fault-injection: signed immutable compatibility ────────────────────────


def test_update_rejects_downgrade(tmp_path, monkeypatch):
    """update-agent rejects a manifest with version lower than current."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    import core.update_protocol as _upd
    import core.version as _ver
    monkeypatch.setattr(_upd, "fetch_manifest", lambda channel: {
        "version": "0.0.1.0", "channel": "stable", "sha256": "a" * 64,
        "signature": "sig", "required": False})
    monkeypatch.setattr(_upd, "validate_manifest", lambda *a, **kw: None)
    monkeypatch.setattr(_upd, "validate_replay_state", lambda *a, **kw: None)
    monkeypatch.setattr(_ver, "application_version", lambda: "0.0.2.0")
    request = tmp_path / "requests" / "test.json"
    request.parent.mkdir()
    request.write_text(json.dumps({
        "request_id": "a" * 32, "action": "update",
        "target_version": "0.0.1.0"}), encoding="utf-8")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    result = agent.process_request(tmp_path, state_dir, request, skip_drain=True)
    assert result is False
    status = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
    assert "downgrade" in status.get("message", "").lower()


def test_update_disk_full_journals_failure_and_retry_succeeds(tmp_path, monkeypatch):
    """Injected ENOSPC during package download is journaled, leaves no applied
    runtime change, and the same operation can be retried after space is freed."""
    agent = _load_agent()
    import errno
    import core.update_protocol as _upd
    import core.version as _ver
    monkeypatch.setattr(_upd, "fetch_manifest", lambda channel: {
        "version": "0.0.2.0", "channel": "stable", "sha256": "d" * 64,
        "signature": "sig", "required": False})
    monkeypatch.setattr(_upd, "validate_manifest", lambda *a, **kw: None)
    monkeypatch.setattr(_upd, "validate_replay_state", lambda *a, **kw: None)
    monkeypatch.setattr(_ver, "application_version", lambda: "0.0.1.0")
    applied = []
    monkeypatch.setattr(agent, "run", lambda cmd, root, **kw: "")
    monkeypatch.setattr(agent, "run_fenced",
                        lambda cmd, root, state, lease, env=None: applied.append(cmd[-1]) or "")

    def disk_full(_manifest, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"partial")
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(_upd, "download_package", disk_full)

    state_dir = tmp_path / "state"
    requests = state_dir / "requests"
    requests.mkdir(parents=True)
    first = requests / ("f" * 32 + ".json")
    first.write_text(json.dumps({"request_id": "f" * 32, "action": "update"}),
                     encoding="utf-8")
    assert agent.process_request(tmp_path, state_dir, first, skip_drain=True) is False
    assert not applied, "ENOSPC still reached the privileged apply"
    assert not first.exists()
    status = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "FAILED"
    assert "space" in status["message"].lower()
    journal = [json.loads(line) for line in
               (state_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(event.get("operation_id") == "f" * 32 for event in journal)
    assert all(event.get("event_hash") for event in journal)

    def download(_manifest, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"package")
        return path
    monkeypatch.setattr(_upd, "download_package", download)
    second = requests / ("a" * 32 + ".json")
    second.write_text(json.dumps({"request_id": "a" * 32, "action": "update"}),
                      encoding="utf-8")
    assert agent.process_request(tmp_path, state_dir, second, skip_drain=True) is True
    assert applied == ["0.0.2.0"]
    status = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "SUCCEEDED" and status["progress"] == 100

def test_update_timeout_rolls_back_and_reports_correlated_error(tmp_path, monkeypatch):
    """A host command timeout is a correlated failure: rollback runs and the
    operation reports ROLLED_BACK instead of hanging or claiming success."""
    _assert_failed_apply_rolls_back(tmp_path, monkeypatch, "Command timed out after 1 seconds", "timed out")


def test_failed_health_check_rolls_back(tmp_path, monkeypatch):
    """#415 AC1: the apply stage exits non-zero when CORE, PostgreSQL or Redis fail
    the health check; that exit must start the existing rollback."""
    _assert_failed_apply_rolls_back(
        tmp_path, monkeypatch,
        "Update health check failed; the update agent will rollback automatically.", "health check failed")


def _assert_failed_apply_rolls_back(tmp_path, monkeypatch, failure, expected):
    agent = _load_agent()
    monkeypatch.setattr(agent, "verify_restored_release", lambda: None)
    import core.update_protocol as _upd
    import core.version as _ver
    monkeypatch.setattr(_upd, "fetch_manifest", lambda channel: {
        "version": "0.0.2.0", "channel": "stable", "sha256": "e" * 64,
        "signature": "sig", "required": False})
    monkeypatch.setattr(_upd, "validate_manifest", lambda *a, **kw: None)
    monkeypatch.setattr(_upd, "validate_replay_state", lambda *a, **kw: None)
    monkeypatch.setattr(_ver, "application_version", lambda: "0.0.1.0")
    monkeypatch.setattr(_upd, "download_package",
                        lambda _manifest, path: (path.parent.mkdir(parents=True, exist_ok=True),
                                                 path.write_bytes(b"package"), path)[-1])
    commands = []
    monkeypatch.setattr(agent, "run", lambda cmd, root, **kw: commands.append(cmd) or "")
    def timed_out(cmd, *_args, **_kwargs):
        if "verify-update-recovery" in cmd:
            return ""
        if "rollback" in cmd:
            return commands.append(cmd) or ""
        raise RuntimeError(failure)
    monkeypatch.setattr(agent, "run_fenced", timed_out)

    state_dir = tmp_path / "state"
    requests = state_dir / "requests"
    requests.mkdir(parents=True)
    request = requests / ("b" * 32 + ".json")
    request.write_text(json.dumps({"request_id": "b" * 32, "action": "update"}),
                       encoding="utf-8")
    assert agent.process_request(tmp_path, state_dir, request, skip_drain=True) is False
    assert any("rollback" in " ".join(cmd) for cmd in commands)
    status = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "ROLLED_BACK"
    assert expected in status["message"].lower() or expected in " ".join(status.get("log", [])).lower()
    assert not request.exists()

def test_update_rejects_missing_root_metadata(tmp_path, monkeypatch):
    """update-agent rejects when REQUIRE_OFFLINE_ROOT=true but no root metadata."""
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("REQUIRE_OFFLINE_ROOT", "true")
    monkeypatch.delenv("UPDATE_ROOT_METADATA", raising=False)
    monkeypatch.delenv("UPDATE_ROOT_KEYS", raising=False)
    import core.update_protocol as _upd
    monkeypatch.setattr(_upd, "fetch_manifest", lambda channel: {
        "version": "0.0.2.0", "channel": "stable", "sha256": "b" * 64,
        "signature": "sig", "required": False})
    monkeypatch.setattr(_upd, "validate_manifest", lambda *a, **kw: None)
    monkeypatch.setattr(_upd, "validate_replay_state", lambda *a, **kw: None)
    request = tmp_path / "requests" / "test.json"
    request.parent.mkdir()
    request.write_text(json.dumps({
        "request_id": "b" * 32, "action": "update"}), encoding="utf-8")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    result = agent.process_request(tmp_path, state_dir, request, skip_drain=True)
    assert result is False
    status = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
    assert "root" in status.get("message", "").lower()


# ── Fault-injection: runtime / database recovery ───────────────────────────


def test_rollback_invokes_vertep_script(tmp_path, monkeypatch):
    """_attempt_rollback invokes vertep rollback script and sets ROLLED_BACK."""
    agent = _load_agent()
    monkeypatch.setattr(agent, "verify_restored_release", lambda: None)
    commands_run = []
    monkeypatch.setattr(agent, "run_fenced", lambda cmd, *_args, **kw: (
        commands_run.append(cmd), "rollback output")[1])
    monkeypatch.setattr(agent, "atomic_json", lambda *a, **kw: None)
    import core.system_state as _ss
    monkeypatch.setattr(_ss, "set_system_state", lambda *a, **kw: None)
    state = {"state": "RUNNING", "phase": "UPDATING", "log": []}
    agent._attempt_rollback(tmp_path, tmp_path, state, object())
    assert any("rollback" in str(cmd) for cmd in commands_run)
    assert state["state"] == "ROLLED_BACK"


# ── Fault-injection: unsafe archive / symlink / cross-origin ───────────────


def _safe_extract_module():
    """Load safe-extract.py as a module for executor trust boundary tests."""
    spec = importlib.util.spec_from_file_location(
        "safe_extract", Path(__file__).parents[1] / "scripts" / "safe-extract.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def _make_tar(tmp_path: Path, members: list[tuple]) -> Path:
    """Build a tar.gz at tmp_path/archive.tar.gz.

    Each member is (name, content_bytes | None, is_symlink, link_target | None).
    content_bytes=None and is_symlink=False means directory.
    """
    import tarfile as _tf
    import io
    archive = tmp_path / "archive.tar.gz"
    with _tf.open(str(archive), "w:gz") as tar:
        for name, content, is_symlink, link_target in members:
            info = _tf.TarInfo(name=name)
            if is_symlink:
                info.type = _tf.SYMTYPE
                info.linkname = link_target or ""
                tar.addfile(info)
            elif content is None:
                info.type = _tf.DIRTYPE
                tar.addfile(info)
            else:
                data = content if isinstance(content, bytes) else content.encode()
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return archive


def test_safe_extract_rejects_symlink_member(tmp_path):
    """safe-extract.py must refuse any archive member that is a symlink,
    preventing a symlink-following path-traversal attack on the install root."""
    module = _safe_extract_module()
    archive = _make_tar(
        tmp_path,
        [("legit.txt", b"ok", False, None),
         ("evil-link", None, True, "/etc/passwd")],
    )
    dest = tmp_path / "dest"
    with pytest.raises(ValueError, match="Unsafe archive member"):
        module.safe_extract(archive, dest, maximum_bytes=10 * 1024 * 1024)
    # No files should have been extracted before the rejection
    assert not dest.exists() or not (dest / "evil-link").exists()


def test_safe_extract_rejects_path_traversal_member(tmp_path):
    """safe-extract.py must refuse members whose resolved path escapes the
    destination root, closing the unsafe-archive cross-origin attack vector."""
    import tarfile as _tf
    import io
    module = _safe_extract_module()
    archive = tmp_path / "traverse.tar.gz"
    with _tf.open(str(archive), "w:gz") as tar:
        # Use a hardlink-style entry that escapes via '..'
        info = _tf.TarInfo(name="../escape.txt")
        data = b"escaped"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    dest = tmp_path / "dest"
    with pytest.raises(ValueError, match="Unsafe archive member"):
        module.safe_extract(archive, dest, maximum_bytes=10 * 1024 * 1024)


def test_safe_extract_rejects_absolute_path_member(tmp_path):
    """Absolute paths in archive members must be rejected (unsafe archive)."""
    import tarfile as _tf
    import io
    module = _safe_extract_module()
    archive = tmp_path / "absolute.tar.gz"
    with _tf.open(str(archive), "w:gz") as tar:
        info = _tf.TarInfo(name="/etc/cron.d/vertep-evil")
        data = b"* * * * * root id"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    dest = tmp_path / "dest"
    with pytest.raises(ValueError, match="Unsafe archive member"):
        module.safe_extract(archive, dest, maximum_bytes=10 * 1024 * 1024)


def test_safe_extract_rejects_cross_origin_hardlink(tmp_path):
    """A hardlink (LNKTYPE) that escapes the destination must be refused,
    closing the cross-origin extraction attack vector."""
    import tarfile as _tf
    import io
    module = _safe_extract_module()
    archive = tmp_path / "hardlink.tar.gz"
    with _tf.open(str(archive), "w:gz") as tar:
        # First add a real file
        info = _tf.TarInfo(name="real.txt")
        data = b"content"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        # Then a hardlink pointing outside
        lnk = _tf.TarInfo(name="link.txt")
        lnk.type = _tf.LNKTYPE
        lnk.linkname = "../outside.txt"
        tar.addfile(lnk)
    dest = tmp_path / "dest"
    with pytest.raises(ValueError, match="Unsafe archive member"):
        module.safe_extract(archive, dest, maximum_bytes=10 * 1024 * 1024)


def test_safe_extract_rejects_size_bomb(tmp_path):
    """An archive whose uncompressed total exceeds the configured limit
    must be rejected before writing to disk (unsafe archive — zip/tar bomb)."""
    module = _safe_extract_module()
    archive = _make_tar(
        tmp_path,
        [("a.txt", b"A" * 100, False, None),
         ("b.txt", b"B" * 100, False, None)],
    )
    dest = tmp_path / "dest"
    with pytest.raises(ValueError, match="size limit"):
        module.safe_extract(archive, dest, maximum_bytes=150)


def test_safe_extract_accepts_legitimate_archive(tmp_path):
    """A clean archive with regular files and directories must be extracted
    correctly — verifying the executor happy path is not broken."""
    module = _safe_extract_module()
    archive = _make_tar(
        tmp_path,
        [("subdir/", None, False, None),
         ("subdir/config.json", b'{"v":1}', False, None),
         ("run.sh", b"#!/bin/bash\necho ok", False, None)],
    )
    dest = tmp_path / "dest"
    module.safe_extract(archive, dest, maximum_bytes=10 * 1024 * 1024)
    assert (dest / "subdir" / "config.json").read_bytes() == b'{"v":1}'
    assert (dest / "run.sh").exists()


def test_a_request_waits_for_a_busy_lease_instead_of_failing(tmp_path, monkeypatch):
    """#442 D6/D11: an update request next to the running deployment apply was deleted and
    FAILED stayed in the Update Center; now it waits and then takes the lease."""
    import threading
    agent = _load_agent()
    monkeypatch.setenv("UPDATE_LEASE_POLL_SECONDS", "0.05")
    state = {"state": "RUNNING", "message": "Checking signed release manifest", "log": []}
    holder = UpdateLease(tmp_path, "deployment").__enter__()
    threading.Timer(0.3, lambda: holder.__exit__(None, None, None)).start()
    with agent._wait_for_lease(tmp_path, "a" * 32, state) as lease:
        assert json.loads((tmp_path / "update.lock").read_text())["operation_id"] == "a" * 32
        lease.assert_current()
    assert json.loads((tmp_path / "status.json").read_text())["message"] == "Waiting for another update operation to finish"
    monkeypatch.setenv("UPDATE_LEASE_WAIT_SECONDS", "0")
    with UpdateLease(tmp_path, "deployment"):
        with pytest.raises(RuntimeError, match="holds the update lease"):  # bounded wait
            agent._wait_for_lease(tmp_path, "b" * 32, dict(state))


def test_no_systemd_reload_after_gpu_containers_restart():
    """`systemctl enable` reloads systemd unless --no-reload; a reload after the GPU
    restart drops NVIDIA device access again (NVML "Generic operating system error")."""
    root = Path(__file__).parents[1]
    for name in ("bootstrap.sh", "scripts/vertep"):
        text = (root / name).read_text()
        # The GPU restart directly follows the explicit reload in both scripts.
        for line in text[text.index("systemctl daemon-reload"):].splitlines():
            if "systemctl enable" in line:
                assert "--no-reload" in line, f"{name}: {line.strip()}"
