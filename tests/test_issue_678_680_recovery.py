"""Recovery concurrency and durable request identity (issues #678, #680)."""
import importlib.util
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import update_lease

ROOT = Path(__file__).resolve().parents[1]
REQUEST = "a" * 32
TARGET = "0.0.6.68"


def load_agent(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/update-agent.py")
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    return agent


def interrupted(agent, state_dir, *, failed=False):
    record = {"phase": "APPLY", "request_id": REQUEST, "target_version": TARGET}
    if failed:
        record["rollback_failed"] = "Rollback health check failed"
    agent.atomic_json(state_dir / "apply-transaction.json", record)
    agent.atomic_json(state_dir / "status.json", {"state": "RUNNING", "phase": "UPDATING",
                     "request_id": REQUEST, "action": "update", "log": []})
    agent.atomic_json(state_dir / "requests" / f"{REQUEST}.json",
                      {"request_id": REQUEST, "action": "update"})


@pytest.mark.parametrize("first", ["startup", "agent"])
def test_both_runners_recover_one_transaction_only(monkeypatch, tmp_path, first):
    """The actual service entrypoints contend on real file locks."""
    monkeypatch.setenv("UPDATE_LEASE_POLL_SECONDS", "0.01")
    monkeypatch.setenv("VERTEP_ROOT", str(tmp_path))
    state_dir = tmp_path / "config/update"
    monkeypatch.setenv("UPDATE_STATE_DIR", str(state_dir))
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/vertep").touch()
    startup_agent, agent = load_agent("startup_678"), load_agent("queue_678")
    spec = importlib.util.spec_from_file_location("startup_main_678", ROOT / "scripts/startup-recovery.py")
    startup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(startup)
    interrupted(agent, state_dir)
    entered, finish = threading.Event(), threading.Event()
    calls = []

    def make_command(name):
        def command(cmd, *_args, **_kwargs):
            calls.append((name, cmd[-3] if "verify-update-recovery" in cmd else cmd[-1]))
            if "verify-update-recovery" in cmd:
                entered.set()
                assert finish.wait(5)
            return ""
        return command

    for name, module in (("startup", startup_agent), ("agent", agent)):
        monkeypatch.setattr(module, "run_fenced", make_command(name))
        monkeypatch.setattr(module, "verify_restored_release", lambda: None)
    monkeypatch.setattr(startup, "recover_interrupted_update", startup_agent.recover_if_interrupted)
    monkeypatch.setattr(startup, "restart_containers", lambda _root: "stack already running")
    monkeypatch.setattr(startup, "core_is_healthy", lambda: True)
    monkeypatch.setattr(sys, "argv", ["agent", "--root", str(tmp_path), "--state-dir", str(state_dir)])

    launch = {"startup": lambda: startup.main([]), "agent": agent.main}
    second = "agent" if first == "startup" else "startup"
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(launch[first])
        assert entered.wait(5)
        b = pool.submit(launch[second])
        assert not b.done()
        finish.set()
        assert a.result(timeout=5) in (0, None)
        assert b.result(timeout=5) in (0, None)
    assert calls == [(first, "verify-update-recovery"), (first, "rollback")]
    assert not (state_dir / "apply-transaction.json").exists()
    assert not (state_dir / "requests" / f"{REQUEST}.json").exists()
    assert json.loads((state_dir / "status.json").read_text())["state"] == "ROLLED_BACK"


def test_recovery_rechecks_marker_after_waiting_for_real_lease(monkeypatch, tmp_path):
    """Even callers not using the runner wrapper cannot replay a stale marker."""
    monkeypatch.setenv("UPDATE_LEASE_POLL_SECONDS", "0.01")
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    agent = load_agent("lease_678")
    interrupted(agent, tmp_path)
    read = threading.Event()
    original = agent._apply_transaction

    def observed(path):
        record = original(path)
        read.set()
        return record

    monkeypatch.setattr(agent, "_apply_transaction", observed)
    monkeypatch.setattr(agent, "run_fenced", lambda *_a, **_kw: pytest.fail("double rollback"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with update_lease.UpdateLease(tmp_path, REQUEST):
            contender = pool.submit(agent.recover_if_interrupted, tmp_path, tmp_path)
            assert read.wait(5)
            agent._consume_recovered_apply(tmp_path, REQUEST)
        assert contender.result(timeout=5) is False


def test_recovering_postgres_requires_actual_distributed_fence(monkeypatch, tmp_path):
    agent = load_agent("database_678")
    monkeypatch.setenv("UPDATE_LEASE_POLL_SECONDS", "0")
    monkeypatch.setenv("UPDATE_DATABASE_WAIT_SECONDS", "1")
    monkeypatch.setenv("UPDATE_DATABASE_URL", "postgresql://test")
    monkeypatch.setenv("UPDATE_REQUIRE_DISTRIBUTED_FENCE", "true")
    attempts, queries = [], []

    class OperationalError(Exception):
        pass

    class Connection:
        def execute(self, query, params=()):
            queries.append(query)
            row = (True,) if "pg_try_advisory_lock" in query else (17,)
            if "SELECT epoch, operation_id" in query:
                row = (17, REQUEST)
            return SimpleNamespace(fetchone=lambda: row)

        def close(self):
            pass

    def connect(dsn, **kwargs):
        attempts.append(kwargs)
        if len(attempts) == 1:
            raise OperationalError("the database system is not yet accepting connections")
        return Connection()

    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(
        connect=connect, OperationalError=OperationalError))
    with agent._wait_for_lease(tmp_path, REQUEST, None) as lease:
        assert lease.distributed and lease.fence_epoch == 17
        lease.assert_current()
    assert len(attempts) == 2 and attempts[0]["connect_timeout"] == 5
    assert any("pg_try_advisory_lock" in query for query in queries)
    assert any("RETURNING epoch" in query for query in queries)
    assert any("pg_advisory_unlock" in query for query in queries)

    monkeypatch.setenv("UPDATE_DATABASE_WAIT_SECONDS", "0")
    def unavailable(*_a, **_kwargs):
        raise OperationalError("not ready")
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(
        connect=unavailable, OperationalError=OperationalError))
    with pytest.raises(update_lease.UpdateDatabaseUnavailable):
        agent._wait_for_lease(tmp_path, REQUEST, None)
    # A refused connection releases the host lock; it is not bypassed.
    with update_lease.local_update_lock(tmp_path):
        pass


@pytest.mark.parametrize("fail_phase", ["rollback", "health"])
def test_failed_recovery_is_terminal_and_never_replays_same_request(monkeypatch, tmp_path, fail_phase):
    from core.system_state import get_system_state, set_system_state
    agent = load_agent("failure_680")
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    interrupted(agent, tmp_path)
    set_system_state("UPDATING", "interrupted", REQUEST)
    calls = []

    def command(cmd, *_args, **_kwargs):
        calls.append(cmd)
        if cmd[-1] == "rollback":
            # The host may install an older update-agent while rolling back.
            # Its queue cannot resurrect the original apply after reboot.
            assert not (tmp_path / "requests" / f"{REQUEST}.json").exists()
            if fail_phase == "rollback":
                raise RuntimeError("Rollback health check failed")
        return ""

    def verify():
        raise RuntimeError("Restored release is not healthy")

    monkeypatch.setattr(agent, "run_fenced", command)
    monkeypatch.setattr(agent, "verify_restored_release", verify)
    process = []
    monkeypatch.setattr(agent, "process_request", lambda *_args, **_kwargs: process.append(True))
    if fail_phase == "rollback":
        with pytest.raises(RuntimeError, match="Rollback health check failed"):
            agent._run_queue(tmp_path, tmp_path, False)
    else:
        with pytest.raises(SystemExit) as failure:
            agent._run_queue(tmp_path, tmp_path, False)
        assert failure.value.code == 1
    marker = json.loads((tmp_path / "apply-transaction.json").read_text())
    status = json.loads((tmp_path / "status.json").read_text())
    assert marker["target_version"] == TARGET and marker["rollback_failed"]
    # Pre-fix agents only recognize an APPLY phase as recoverable.
    assert marker["phase"] == "ROLLBACK_FAILED"
    assert status["request_id"] == REQUEST and status["target_version"] == TARGET
    assert status["state"] == "FAILED" and status["phase"] == "EMERGENCY"
    assert get_system_state()["state"] == "EMERGENCY"
    assert not (tmp_path / "requests" / f"{REQUEST}.json").exists()

    # Simulate a stale request reappearing, with a different latest release.
    agent.atomic_json(tmp_path / "requests" / f"{REQUEST}.json",
                      {"request_id": REQUEST, "action": "update"})
    monkeypatch.setattr(agent, "run_fenced", lambda *_a, **_kw: pytest.fail("second rollback"))
    monkeypatch.setattr("core.update_protocol.fetch_manifest", lambda *_a: pytest.fail("latest fetched"))
    with pytest.raises(SystemExit):
        agent._run_queue(tmp_path, tmp_path, False)
    assert json.loads((tmp_path / "status.json").read_text()) == status
    assert not process and len(calls) == 2
    assert not (tmp_path / "requests" / f"{REQUEST}.json").exists()

    # The explicit administrator recovery endpoint clears the marker after
    # verifying healthy runtime (covered separately in test_safe_update).
    (tmp_path / "apply-transaction.json").unlink()
    set_system_state("NORMAL", "administrator confirmed", REQUEST)
    new = "b" * 32
    agent.atomic_json(tmp_path / "requests" / f"{new}.json",
                      {"request_id": new, "action": "update", "target_version": "0.0.6.69"})
    processed = []
    monkeypatch.setattr(agent, "process_request", lambda root, state_dir, path, **_kw:
                        processed.append(json.loads(path.read_text())) or True)
    agent._run_queue(tmp_path, tmp_path, True)
    assert [item["request_id"] for item in processed] == [new]


def test_crash_after_terminal_marker_repairs_status_without_mutation(monkeypatch, tmp_path):
    agent = load_agent("terminal_680")
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    interrupted(agent, tmp_path, failed=True)
    monkeypatch.setattr(agent, "run_fenced", lambda *_a, **_kw: pytest.fail("must not retry"))
    assert not agent.recover_if_interrupted(tmp_path, tmp_path)
    result = json.loads((tmp_path / "status.json").read_text())
    assert result["state"] == "FAILED" and result["phase"] == "EMERGENCY"
    assert result["target_version"] == TARGET
    assert not (tmp_path / "requests" / f"{REQUEST}.json").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="GNU tar exclusion is Linux host contract")
def test_legacy_rollback_archive_cannot_overwrite_live_update_protocol(tmp_path):
    # Exercise the actual rollback tar exclusion against an old archive which
    # contains queue, status and lock files. Other config still restores.
    source, dest = tmp_path / "snapshot", tmp_path / "live"
    for base in (source, dest):
        (base / "data/config/update/requests").mkdir(parents=True)
    for name in ("status.json", "apply-transaction.json", "update.lock", f"requests/{REQUEST}.json"):
        (source / "data/config/update" / name).write_text("stale")
        (dest / "data/config/update" / name).write_text("live")
    (source / "data/config/other.json").write_text("restored")
    archive = tmp_path / "old.tar.gz"
    subprocess.run(["tar", "-czf", str(archive), "-C", str(source), "data/config"], check=True)
    script = (ROOT / "scripts/vertep").read_text()
    assert "--exclude=data/config/host-health --exclude=data/config/update" in script
    subprocess.run(["tar", "-xzf", str(archive), "-C", str(dest),
                    "--exclude=data/config/host-health", "--exclude=data/config/update",
                    "--exclude=data/config/deployment-services.json"], check=True)
    assert (dest / "data/config/other.json").read_text() == "restored"
    for path in (dest / "data/config/update").rglob("*.json"):
        assert path.read_text() == "live"
    assert (dest / "data/config/update/update.lock").read_text() == "live"


@pytest.mark.parametrize("capabilities,owner", [(["--cap-drop=ALL"], "0"), ([], "1000")])
def test_rollback_restores_foreign_owned_files_without_chown(tmp_path, capabilities, owner):
    """The production CORE has no capabilities: one uid 1000 file stopped a stand rollback."""
    script = (ROOT / "scripts/vertep").read_text()
    assert script.count("core_extract ") == 2 and "exec -T core tar -xzf" not in script
    if os.getenv("VERTEP_TEST_DOCKER") != "1":
        pytest.skip("set VERTEP_TEST_DOCKER=1 for disposable Docker regression")
    (tmp_path / "opt").mkdir()
    (tmp_path / "opt/x").write_text("ok")
    archive = subprocess.run(["tar", "-czf", "-", "--owner=1000", "--group=1000", "-C", str(tmp_path), "opt/x"],
                             check=True, capture_output=True).stdout
    # The real function; `docker compose exec -T core` is replaced by a disposable container.
    function = script[script.index("core_extract(){"):script.index("release_compose(){")]
    name = f"vertep-extract-{os.getpid()}-{owner}"
    subprocess.run(["docker", "run", "-d", "--rm", "--network=none", "--name", name, *capabilities,
                    "python:3.12-slim", "sleep", "120"], check=True, capture_output=True)
    try:
        fake = f'compose_exec(){{ shift 3; docker exec -i {name} "$@"; }}; compose=(compose_exec)\n'
        done = subprocess.run(["bash", "-euc", fake + function + "core_extract --exclude=opt/none"],
                              input=archive, capture_output=True, timeout=120)
        assert done.returncode == 0, done.stderr
        found = subprocess.run(["docker", "exec", name, "sh", "-c", "stat -c %u /opt/x; cat /opt/x"],
                               check=True, capture_output=True, text=True).stdout
        assert found == f"{owner}\nok"
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def test_same_request_keeps_signed_target_after_process_death(monkeypatch, tmp_path):
    """Kill the real request consumer after target selection, before download."""
    import os
    agent = load_agent("pin_680")
    request_path = tmp_path / "requests" / f"{REQUEST}.json"
    agent.atomic_json(request_path, {"request_id": REQUEST, "action": "update"})
    monkeypatch.setenv("UPDATE_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("UPDATE_ROOT_METADATA", raising=False)
    monkeypatch.delenv("UPDATE_ROOT_KEYS", raising=False)
    monkeypatch.delenv("REQUIRE_OFFLINE_ROOT", raising=False)
    source = r"""
import importlib.util, os, sys
from pathlib import Path
from core import update_protocol, version
root, request, source = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location("pin_child", source)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)
version.application_version = lambda: "0.0.6.67"
update_protocol.fetch_manifest = lambda *a: {"version": "0.0.6.68"}
update_protocol.validate_manifest = lambda *a, **k: None
update_protocol.validate_replay_state = lambda *a: None
update_protocol.download_package = lambda *a: os._exit(47)
agent.process_request(root, root, request, skip_drain=True)
"""
    child = subprocess.run([sys.executable, "-c", source, str(tmp_path), str(request_path),
                            str(ROOT / "scripts/update-agent.py")], env={**os.environ, "PYTHONPATH": str(ROOT)},
                           capture_output=True, timeout=30, text=True)
    assert child.returncode == 47, child.stderr
    assert json.loads(request_path.read_text())["target_version"] == TARGET
    assert not (tmp_path / "apply-transaction.json").exists()

    fetched = []
    def fetch(channel, requested=None):
        fetched.append(requested)
        return {"version": requested or "0.0.6.69"}

    def stop(*_a):
        raise RuntimeError("stop after verifying pinned target")
    monkeypatch.setattr("core.version.application_version", lambda: "0.0.6.67")
    monkeypatch.setattr("core.update_protocol.fetch_manifest", fetch)
    monkeypatch.setattr("core.update_protocol.validate_manifest", lambda *_a, **_kw: None)
    monkeypatch.setattr("core.update_protocol.validate_replay_state", lambda *_a: None)
    monkeypatch.setattr("core.update_protocol.download_package", stop)
    assert not agent.process_request(tmp_path, tmp_path, request_path, skip_drain=True)
    assert fetched == [TARGET]


def test_runner_wait_timeout_defers_to_peer_without_failing(monkeypatch, tmp_path):
    """A running peer may legitimately outlive the bounded orchestration wait."""
    monkeypatch.setenv("VERTEP_ROOT", str(tmp_path))
    monkeypatch.setenv("UPDATE_RUNNER_WAIT_SECONDS", "0")
    state_dir = tmp_path / "config/update"
    monkeypatch.setenv("UPDATE_STATE_DIR", str(state_dir))
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/vertep").touch()
    agent = load_agent("defer_678")
    spec = importlib.util.spec_from_file_location("startup_defer_678", ROOT / "scripts/startup-recovery.py")
    startup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(startup)
    interrupted(agent, state_dir)
    monkeypatch.setattr(agent, "_run_queue", lambda *_a: pytest.fail("contending queue ran"))
    monkeypatch.setattr(startup, "_recover_startup", lambda *_a: pytest.fail("contending recovery ran"))
    monkeypatch.setattr(sys, "argv", ["agent", "--root", str(tmp_path), "--state-dir", str(state_dir)])
    with update_lease.update_runner_lock(state_dir):
        assert startup.main([]) == 0
        assert agent.main() is None
    assert (state_dir / "requests" / f"{REQUEST}.json").exists()
    assert json.loads((state_dir / "status.json").read_text())["state"] == "RUNNING"
