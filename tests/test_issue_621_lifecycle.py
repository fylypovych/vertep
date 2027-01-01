"""Non-host regressions for transaction and recovery boundaries in #621."""
import os
import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from core import removal
from core import system_state
from core import update_protocol
from core import version


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("update_621", ROOT / "scripts/update-agent.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


@pytest.mark.parametrize("fail_check", [False, True])
def test_read_only_update_check_does_not_change_manual_maintenance(tmp_path, monkeypatch, fail_check):
    (tmp_path / "system-state.json").write_text('{"state":"MAINTENANCE","operation_id":null}')
    monkeypatch.setattr(version, "application_version", lambda: "0.0.5.62")
    monkeypatch.setattr(update_protocol, "validate_manifest", lambda *a, **k: None)
    monkeypatch.setattr(update_protocol, "validate_replay_state", lambda *a, **k: None)

    def manifest(*_args):
        if fail_check:
            raise OSError("registry offline")
        return {"version": "0.0.5.63"}

    monkeypatch.setattr(update_protocol, "fetch_manifest", manifest)
    monkeypatch.setattr(system_state, "set_system_state",
                        lambda *a, **k: pytest.fail("read-only check wrote global mode"))
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"action": "check", "request_id": "a" * 32}))
    assert agent.process_request(tmp_path, tmp_path, request) is not fail_check
    assert json.loads((tmp_path / "system-state.json").read_text())["state"] == "MAINTENANCE"


@pytest.mark.parametrize("busy_at,expected", [(1, []), (2, ["stop vertep-update.path", "start vertep-update.path"])])
def test_bootstrap_executor_race_restores_only_previous_active_triggers(busy_at, expected):
    source = (ROOT / "bootstrap.sh").read_text()
    hooks = source[source.index("snapshot_taken=false"): source.index("progress(){")]
    block = source[source.index("check_bootstrap_executors(){"): source.index('progress "Detecting hardware"')]
    shell = f"""set -Eeuo pipefail
checks=0
systemctl() {{
  if [[ $1 == show ]]; then
    case "${{@: -1}}" in
      vertep-update.service)
        if (( ++checks == {busy_at} )); then echo active; else echo inactive; fi ;;
      vertep-update.path) echo active ;;
      *) echo inactive ;;
    esac
  else
    printf '%s\\n' "$*" >&3
  fi
}}
exec 3>&1
{hooks}
""" + block.replace('executor_state=$(systemctl show -p ActiveState --value "$executor" 2>/dev/null)', '''
    if [[ $executor == vertep-update.service ]]; then ((++checks)); fi
    executor_state=$(systemctl show -p ActiveState --value "$executor" 2>/dev/null)''').replace('(( ++checks ==', '(( checks ==')
    # shell functions run in command substitution, so keep the executor counter
    # in the caller, outside the substitution; all systemctl calls are fakes.
    shell = shell.replace("(( ++checks ==", "(( checks ==")
    result = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, timeout=5)
    assert result.returncode == 1
    assert result.stdout.splitlines() == expected
    assert "currently active" in result.stderr


def test_removal_resume_only_continues_finalization_after_config_is_gone(tmp_path, monkeypatch):
    root, journal = tmp_path / "install", tmp_path / "journal"
    journal.mkdir()
    host = SimpleNamespace(root=root, system=tmp_path)
    plan = {"root": str(root), "installation_id": "original", "purge_data": True,
            "plan_sha256": "a" * 64, "blocked": []}
    removal.atomic(journal / "state.json", {"state": "FINALIZING", "plan": plan,
                                            "finalization_cleanup_complete": True})
    monkeypatch.setattr(removal, "_execute", lambda *args: pytest.fail("earlier cleanup was repeated"))
    monkeypatch.setattr(removal, "stop_update_units", lambda *args: pytest.fail("host units were touched"))
    original = removal._finish_purge
    monkeypatch.setattr(removal, "_finish_purge", lambda *a: (_ for _ in ()).throw(OSError("interrupted")))
    with pytest.raises(OSError, match="interrupted"):
        removal.execute(host, plan, journal, resume=True)
    assert removal.find_journal(tmp_path, root) == journal
    monkeypatch.setattr(removal, "_finish_purge", original)
    assert removal.execute(host, plan, journal, resume=True)["state"] == "SUCCEEDED"
    assert not root.exists()


@pytest.mark.parametrize("fail_import", [False, True])
def test_host_pg_restore_is_one_transaction_then_independent_read(tmp_path, fail_import):
    source = (ROOT / "scripts/vertep").read_text().split("  rollback)\n", 1)[1]
    sql = source[source.index('      # The schema replacement'):source.index('      if [[ -s "$backup/storage.tar.gz" ]]; then')]
    (tmp_path / "postgres.sql").write_text(
        "-- synthetic PostgreSQL dump\nCREATE SCHEMA mod_brands;\nCREATE SCHEMA mod_characters;\n"
        "ALTER SCHEMA mod_brands OWNER TO mod_brands_1;\nCREATE SCHEMA other;\n"
        "COPY public.notes (body) FROM stdin;\nCREATE SCHEMA mod_later;\n\\.\n")
    shell = f"""set -Eeuo pipefail
backup={tmp_path}
compose=(fake_docker)
fake_docker() {{
  printf '%s\\n' "$*"
  if [[ " $* " == *' --single-transaction '* ]]; then
    read -r payload
    [[ "$payload" == '-- synthetic PostgreSQL dump' ]]
    return {int(fail_import)}
  fi
}}
""" + sql
    result = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, timeout=5)
    calls = result.stdout.splitlines()
    assert "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" in calls[0]
    assert ("DROP SCHEMA IF EXISTS mod_brands CASCADE; DROP SCHEMA IF EXISTS mod_characters CASCADE;"
            in calls[0]) and "other" not in calls[0] and "mod_later" not in calls[0]
    assert "--single-transaction" in calls[0] and "-f -" in calls[0]
    assert "-v ON_ERROR_STOP=1" in calls[0]
    if fail_import:
        assert result.returncode == 1 and len(calls) == 1
    else:
        assert result.returncode == 0 and len(calls) == 3
        assert "--single-transaction" not in calls[1] and "public.schema_migrations" in calls[1]
        # The dump carries UPDATING: every rollback but the one of that same operation ends it (#703).
        assert "state='NORMAL'" in calls[2] and "WHERE state='UPDATING'" in calls[2]
        assert calls[2].endswith("operation_id IS DISTINCT FROM '';")
        status = tmp_path / "status.json"
        for request, expected in (("a" * 32, "a" * 32), ("x'; DROP", "")):
            status.write_text(json.dumps({"request_id": request}))
            agent = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, timeout=5,
                                   env={**os.environ, "VERTEP_UPDATE_STATUS_FILE": str(status)})
            assert agent.returncode == 0 and agent.stdout.splitlines()[2].endswith(f"IS DISTINCT FROM '{expected}';")


def _finalizing_case(tmp_path):
    root, journal = tmp_path / "install", tmp_path / "journal"
    journal.mkdir()
    config = root / "config"
    config.mkdir(parents=True)
    plan = {"root": str(root), "installation_id": "original", "purge_data": True,
            "plan_sha256": "a" * 64, "blocked": []}
    host = SimpleNamespace(root=root, system=tmp_path)
    return host, plan, journal, config


@pytest.mark.parametrize("reason", ["different-installation", "different-marker", "missing-marker"])
def test_resume_cannot_use_an_old_plan_on_a_new_install(tmp_path, monkeypatch, reason):
    host, plan, journal, config = _finalizing_case(tmp_path)
    if reason == "different-installation":
        removal.atomic(config / "removal-ownership.json",
                       {"root": str(host.root), "installation_id": "different"})
        removal.atomic(config / "removal-in-progress.json", removal._removal_marker(plan))
    elif reason == "different-marker":
        removal.atomic(config / "removal-in-progress.json",
                       {"installation_id": "original", "plan_sha256": "b" * 64})
    removal.atomic(journal / "state.json", {"state": "FINALIZING", "plan": plan})
    monkeypatch.setattr(removal, "_finish_purge", lambda *args: pytest.fail("cleanup on another install"))
    with pytest.raises(RuntimeError, match="інша інсталяція|Маркер видалення"):
        removal.execute(host, plan, journal, resume=True)


def test_resume_after_checkpoint_only_cleans_old_empty_directories(tmp_path, monkeypatch):
    host, plan, journal, config = _finalizing_case(tmp_path)
    # A hand-added directory remains when the marker has already been removed.
    # An old 'other' entry must not cause another round of recursive cleanup.
    retained = host.root / "some-directory"
    retained.mkdir()
    plan["other"] = []
    dirs = {str(d): [d.stat().st_dev, d.stat().st_ino] for d in (host.root, config)}
    removal.atomic(journal / "state.json", {"state": "FINALIZING", "plan": plan,
                                            "finalization_cleanup_complete": True,
                                            "finalization_directories": dirs})
    monkeypatch.setattr(removal.shutil, "rmtree", lambda *_a: pytest.fail("repeated recursive work"))
    result = removal.execute(host, plan, journal, resume=True)
    assert result["state"] == "PARTIAL"
    assert retained.is_dir()


def test_bootstrap_refuses_exact_root_with_valid_exterior_journal(tmp_path):
    source = (ROOT / "bootstrap.sh").read_text()
    script = source.split("import json\nfrom pathlib import Path\nimport sys\nimport stat\n", 1)[1]
    script = "import json\nfrom pathlib import Path\nimport sys\nimport stat\n" + script.split("PY_FIND_REMOVAL", 1)[0]
    root = tmp_path / "installation"
    exterior = tmp_path / "exterior"
    directory = exterior / "mock-id"
    directory.mkdir(parents=True)
    (directory / "state.json").write_text(json.dumps({"state": "FINALIZING", "plan": {"root": str(root)}}))
    import os
    script = script.replace('Path("/var/lib/vertep-remove")', f"Path({str(exterior)!r})")
    script = script.replace("st_uid != 0", f"st_uid != {os.getuid()}")
    import sys
    assert subprocess.run([sys.executable, "-c", script, str(root)], check=False).returncode == 1
    assert subprocess.run([sys.executable, "-c", script, str(root) + "-different"], check=False).returncode == 0
