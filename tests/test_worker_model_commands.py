"""Worker-side model lifecycle — Issue i.0.0.0.78 remainder.

Covers the node-local half of the per-node model pull contract: catalog
reporting (role gating + cache) and heartbeat model command execution
(dedup, cancel, progress streaming, unsupported actions).
"""

import json
import shutil
import threading
import time
from pathlib import Path

import httpx
import pytest

import worker.model_commands as model_commands
import worker.service as worker_service
from worker.service import (
    _MODEL_CATALOG_CACHE,
    _MODEL_COMMANDS,
    _MODEL_COMMANDS_LOCK,
    _MODEL_COMMAND_LIMIT,
    _run_model_command,
    handle_model_command,
    text_model_catalog,
)


@pytest.fixture(autouse=True)
def _clean_state():
    def _reset():
        with _MODEL_COMMANDS_LOCK:
            _MODEL_COMMANDS.clear()
        _MODEL_CATALOG_CACHE.update(value={}, loaded=False, checked_at=0.0)
    _reset()
    yield
    _reset()


def _apply_modules(monkeypatch, tmp_path, *modules):
    """Host plan a Worker reads from NODE_CONFIG_PATH: the modules CORE applied to this node."""
    from core.deployment_plan import create_modular_plan, deployment_services
    from core.version import application_version
    plan = create_modular_plan(deployment_services(), "worker", application_version(), list(modules))
    (tmp_path / "deployment-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setenv("NODE_CONFIG_PATH", str(tmp_path / "node-credentials.json"))


def _op_id(seed: str = "a") -> str:
    return (seed * 32)[:32]


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _FakeStream:
    status_code = 200

    def __init__(self, lines):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def iter_lines(self):
        return iter(self._lines)

    def close(self):
        return None


class _FakeClient:
    lines: list[str] = []

    def __init__(self, *_args, **_kwargs):
        pass

    def stream(self, *_args, **_kwargs):
        return _FakeStream(list(self.lines))

    def request(self, *_args, **_kwargs):
        raise AssertionError("not used in these tests")

    def close(self):
        return None


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------

class TestTextModelCatalog:
    def test_worker_without_text_module_reports_no_catalog(self, monkeypatch, tmp_path):
        _apply_modules(monkeypatch, tmp_path, "image")
        monkeypatch.setattr(
            worker_service.httpx, "get",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("no fetch")))
        assert text_model_catalog() == {}

    def test_text_module_fetches_sorted_catalog(self, monkeypatch, tmp_path):
        _apply_modules(monkeypatch, tmp_path, "text")
        calls = {"n": 0}

        def _get(url, **_kwargs):
            calls["n"] += 1
            assert url.endswith("/api/tags")
            return _FakeResponse({"models": [{"name": "zeta"}, {"name": "alpha"},
                                              {"name": "alpha"}]})

        monkeypatch.setattr(worker_service.httpx, "get", _get)
        assert text_model_catalog() == {"models": ["alpha", "zeta"]}
        assert calls["n"] == 1

    def test_catalog_is_cached_between_heartbeats(self, monkeypatch, tmp_path):
        _apply_modules(monkeypatch, tmp_path, "text")
        monkeypatch.setenv("MODEL_CATALOG_INTERVAL_SECONDS", "30")
        calls = {"n": 0}

        def _get(*_a, **_k):
            calls["n"] += 1
            return _FakeResponse({"models": [{"name": "m1"}]})

        monkeypatch.setattr(worker_service.httpx, "get", _get)
        assert text_model_catalog() == {"models": ["m1"]}
        assert text_model_catalog() == {"models": ["m1"]}
        assert calls["n"] == 1

    def test_cache_expires_after_interval(self, monkeypatch, tmp_path):
        _apply_modules(monkeypatch, tmp_path, "text")
        monkeypatch.setenv("MODEL_CATALOG_INTERVAL_SECONDS", "0")
        calls = {"n": 0}

        def _get(*_a, **_k):
            calls["n"] += 1
            return _FakeResponse({"models": [{"name": f"m{calls['n']}"}]})

        monkeypatch.setattr(worker_service.httpx, "get", _get)
        assert text_model_catalog() == {"models": ["m1"]}
        assert text_model_catalog() == {"models": ["m2"]}

    def test_text_module_alongside_other_modules_still_reports_catalog(self, monkeypatch, tmp_path):
        _apply_modules(monkeypatch, tmp_path, "image", "text")
        monkeypatch.setattr(
            worker_service.httpx, "get",
            lambda *a, **k: _FakeResponse({"models": [{"name": "m"}]}))
        assert text_model_catalog() == {"models": ["m"]}

    def test_runtime_error_keeps_previous_catalog(self, monkeypatch, tmp_path):
        _apply_modules(monkeypatch, tmp_path, "text")
        state = {"fail": False}

        def _get(*_a, **_k):
            if state["fail"]:
                raise httpx.ConnectError("down")
            return _FakeResponse({"models": [{"name": "m1"}]})

        monkeypatch.setattr(worker_service.httpx, "get", _get)
        assert text_model_catalog() == {"models": ["m1"]}
        state["fail"] = True
        monkeypatch.setenv("MODEL_CATALOG_INTERVAL_SECONDS", "0")
        assert text_model_catalog() == {"models": ["m1"]}

    def test_first_failure_reports_empty_catalog(self, monkeypatch, tmp_path):
        _apply_modules(monkeypatch, tmp_path, "text")
        monkeypatch.setattr(
            worker_service.httpx, "get",
            lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
        assert text_model_catalog() == {}


# ---------------------------------------------------------------------------
# Command dispatch
# ---------------------------------------------------------------------------

class TestHandleModelCommand:
    def test_ignores_non_dict_and_bad_operation_id(self, monkeypatch):
        spawned = []
        monkeypatch.setattr(
            model_commands, "_run_model_command",
            lambda *a, **k: spawned.append(a))
        handle_model_command(None, "http://core", "node", {})
        handle_model_command("nope", "http://core", "node", {})
        handle_model_command({"operation_id": "short", "action": "pull"},
                             "http://core", "node", {})
        handle_model_command({"operation_id": "zz" * 16, "action": "pull"},
                             "http://core", "node", {})
        assert spawned == []

    def test_starts_command_once(self, monkeypatch):
        spawned = []
        gate = threading.Event()

        def _stub(*_a, **_k):
            spawned.append(1)
            gate.wait(2)

        monkeypatch.setattr(model_commands, "_run_model_command", _stub)
        command = {"operation_id": _op_id(), "action": "pull", "model": "m"}
        handle_model_command(command, "http://core", "node", {})
        handle_model_command(command, "http://core", "node", {})
        gate.set()
        time.sleep(0.05)
        assert len(spawned) == 1

    def test_cancel_sets_existing_event(self, monkeypatch):
        spawned = []
        gate = threading.Event()

        def _stub(*_a, **_kwargs):
            spawned.append(1)
            gate.wait(2)

        monkeypatch.setattr(model_commands, "_run_model_command", _stub)
        command = {"operation_id": _op_id("b"), "action": "pull", "model": "m"}
        handle_model_command(command, "http://core", "node", {})
        with _MODEL_COMMANDS_LOCK:
            entry = _MODEL_COMMANDS[command["operation_id"]]
            assert entry["thread"].is_alive()
        handle_model_command(
            {"operation_id": command["operation_id"], "action": "cancel"},
            "http://core", "node", {})
        assert entry["cancel"].is_set()
        gate.set()
        time.sleep(0.05)
        assert len(spawned) == 1

    def test_prunes_dead_entries_over_limit(self, monkeypatch):
        spawned = []
        monkeypatch.setattr(
            model_commands, "_run_model_command",
            lambda *a, **k: spawned.append(1))
        for i in range(_MODEL_COMMAND_LIMIT + 6):
            thread = threading.Thread(target=lambda: None)
            thread.start()
            thread.join()
            with _MODEL_COMMANDS_LOCK:
                _MODEL_COMMANDS[f"{i:032x}"] = {
                    "thread": thread, "cancel": threading.Event()}
        with _MODEL_COMMANDS_LOCK:
            assert len(_MODEL_COMMANDS) > _MODEL_COMMAND_LIMIT
        handle_model_command({"operation_id": _op_id("c"), "action": "pull"},
                             "http://core", "node", {})
        with _MODEL_COMMANDS_LOCK:
            assert len(_MODEL_COMMANDS) == 1
        time.sleep(0.05)
        assert spawned == [1]


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

class TestRunModelCommand:
    def _capture(self, monkeypatch, cancel_results=None):
        calls = []
        results = cancel_results or []

        def _report(client, core, node_name, operation_id, status, phase,
                    progress, error=None):
            calls.append({"status": status, "phase": phase,
                          "progress": progress, "error": error})
            if results:
                return results.pop(0)
            return False

        monkeypatch.setattr(model_commands, "_report_model_progress", _report)
        return calls

    def test_cancel_action_reports_cancelled(self, monkeypatch):
        calls = self._capture(monkeypatch)
        _run_model_command("http://core", "node",
                           {"operation_id": _op_id(), "action": "cancel"},
                           {}, threading.Event())
        assert [c["status"] for c in calls] == ["CANCELLED"]
        assert calls[0]["error"]

    def test_unsupported_action_fails(self, monkeypatch):
        calls = self._capture(monkeypatch)
        _run_model_command("http://core", "node",
                           {"operation_id": _op_id(), "action": "explode"},
                           {}, threading.Event())
        assert calls[-1]["status"] == "FAILED"
        assert "Unsupported" in calls[-1]["error"]

    def test_pull_streams_progress_to_completion(self, monkeypatch):
        calls = self._capture(monkeypatch)
        monkeypatch.setattr(worker_service.httpx, "Client", _FakeClient)
        _FakeClient.lines = [
            json.dumps({"status": "pulling manifest"}),
            json.dumps({"completed": 50, "total": 100}),
            json.dumps({"completed": 100, "total": 100}),
            json.dumps({"status": "success"}),
            "not-json",
        ]
        _run_model_command("http://core", "node",
                           {"operation_id": _op_id(), "action": "pull",
                            "model": "llama3"},
                           {}, threading.Event())
        statuses = [c["status"] for c in calls]
        assert statuses[0] == "RUNNING"
        assert statuses[-1] == "COMPLETED"
        assert any(c["progress"] == 100 for c in calls)
        assert all(c["error"] is None for c in calls if c["status"] != "FAILED")

    def test_eof_without_terminal_success_reports_failure(self, monkeypatch):
        """Issue i.0.0.1.69: EOF without the explicit Ollama ``success`` event
        is a broken stream, never a COMPLETED pull."""
        calls = self._capture(monkeypatch)
        monkeypatch.setattr(worker_service.httpx, "Client", _FakeClient)
        _FakeClient.lines = [
            json.dumps({"status": "pulling manifest"}),
            json.dumps({"completed": 100, "total": 100}),
        ]
        _run_model_command("http://core", "node",
                           {"operation_id": _op_id("e"), "action": "pull"},
                           {}, threading.Event())
        assert calls[-1]["status"] == "FAILED"
        assert "terminal success" in calls[-1]["error"]
        assert "COMPLETED" not in [c["status"] for c in calls]

    def test_cancel_interrupts_stalled_pull_stream(self, monkeypatch):
        """Issue i.0.0.1.69: cancellation closes the active transport instead
        of waiting for the next line from a stalled stream."""
        calls = self._capture(monkeypatch)

        class _StalledStream:
            status_code = 200

            def __init__(self):
                self.started = threading.Event()
                self.closed = threading.Event()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def iter_lines(self):
                yield json.dumps({"status": "pulling manifest"})
                self.started.set()
                if not self.closed.wait(timeout=5):
                    raise httpx.ReadError("stream stalled")
                raise httpx.ReadError("stream closed by cancellation")

            def close(self):
                self.closed.set()

        stream = _StalledStream()

        class _StalledClient:
            def __init__(self, *_args, **_kwargs):
                pass

            def stream(self, *_args, **_kwargs):
                return stream

            def close(self):
                return None

        monkeypatch.setattr(worker_service.httpx, "Client", _StalledClient)
        cancel = threading.Event()
        thread = threading.Thread(
            target=_run_model_command,
            args=("http://core", "node",
                  {"operation_id": _op_id("s"), "action": "pull"}, {}, cancel))
        thread.start()
        assert stream.started.wait(timeout=2)
        cancel.set()
        thread.join(timeout=2)
        # The stalled transport was aborted promptly, not after the read timeout.
        assert not thread.is_alive()
        statuses = [c["status"] for c in calls]
        assert statuses[-1] == "CANCELLED"
        assert "COMPLETED" not in statuses
        assert "FAILED" not in statuses

    def test_core_cancel_requested_stops_pull(self, monkeypatch):
        calls = self._capture(monkeypatch, cancel_results=[True])
        monkeypatch.setattr(worker_service.httpx, "Client", _FakeClient)
        _FakeClient.lines = [json.dumps({"completed": 10, "total": 100})]
        _run_model_command("http://core", "node",
                           {"operation_id": _op_id(), "action": "pull"},
                           {}, threading.Event())
        assert "CANCELLED" in [c["status"] for c in calls]
        assert "COMPLETED" not in [c["status"] for c in calls]

    def test_stream_error_event_fails(self, monkeypatch):
        calls = self._capture(monkeypatch)
        monkeypatch.setattr(worker_service.httpx, "Client", _FakeClient)
        _FakeClient.lines = [json.dumps({"error": "model not found"})]
        _run_model_command("http://core", "node",
                           {"operation_id": _op_id(), "action": "pull"},
                           {}, threading.Event())
        assert calls[-1]["status"] == "FAILED"
        assert "model not found" in calls[-1]["error"]

    def test_transport_failure_is_reported(self, monkeypatch):
        calls = self._capture(monkeypatch)

        class _Boom:
            def __init__(self, *_a, **_k):
                raise httpx.ConnectError("no route to host")

        monkeypatch.setattr(worker_service.httpx, "Client", _Boom)
        _run_model_command("http://core", "node",
                           {"operation_id": _op_id(), "action": "pull"},
                           {}, threading.Event())
        assert calls[-1]["status"] == "FAILED"

    def test_entry_is_released_after_run(self, monkeypatch):
        self._capture(monkeypatch)
        monkeypatch.setattr(worker_service.httpx, "Client", _FakeClient)
        _FakeClient.lines = []
        operation_id = _op_id("d")
        cancel = threading.Event()
        with _MODEL_COMMANDS_LOCK:
            _MODEL_COMMANDS[operation_id] = {
                "thread": threading.Thread(target=lambda: None),
                "cancel": cancel}
        _run_model_command("http://core", "node",
                           {"operation_id": operation_id, "action": "pull"},
                           {}, cancel)
        with _MODEL_COMMANDS_LOCK:
            assert operation_id not in _MODEL_COMMANDS


# ---------------------------------------------------------------------------
# Disk-space guard
# ---------------------------------------------------------------------------


class TestDiskSpaceGuard:
    """Tests for _check_worker_disk_space and _model_download_bytes."""

    def test_model_download_bytes_known_model(self, monkeypatch, tmp_path):
        catalog_path = tmp_path / "ollama_catalog.json"
        catalog_path.write_text(json.dumps({
            "schema": 1,
            "models": [{"name": "llama3.2:1b", "download_bytes": 1321098329}],
        }))
        monkeypatch.setattr(model_commands, "OLLAMA_CATALOG_PATH", catalog_path)
        assert model_commands._model_download_bytes("llama3.2:1b") == 1321098329
        assert model_commands._model_download_bytes("unknown:model") == 0

    def test_model_download_bytes_missing_catalog(self, monkeypatch, tmp_path):
        monkeypatch.setattr(model_commands, "OLLAMA_CATALOG_PATH", tmp_path / "missing.json")
        assert model_commands._model_download_bytes("llama3.2:1b") == 0

    def test_resolve_ollama_models_path_from_env(self, monkeypatch, tmp_path):
        """OLLAMA_MODELS_DIR env var is respected."""
        models_dir = tmp_path / "ollama_models"
        models_dir.mkdir()
        monkeypatch.setenv("OLLAMA_MODELS_DIR", str(models_dir))
        path = model_commands._resolve_ollama_models_path()
        assert path == models_dir

    def test_resolve_ollama_models_path_fallback(self, monkeypatch, tmp_path):
        """Falls back to first existing candidate directory."""
        monkeypatch.delenv("OLLAMA_MODELS_DIR", raising=False)
        monkeypatch.delenv("OLLAMA_MODELS", raising=False)
        # Create a candidate directory at one of the default locations
        candidate = tmp_path / ".ollama" / "models"
        candidate.mkdir(parents=True)
        # Patch Path.home to return our temp path
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        is_dir = Path.is_dir
        monkeypatch.setattr(Path, "is_dir", lambda path: is_dir(path) if path.is_relative_to(tmp_path) else False)
        path = model_commands._resolve_ollama_models_path()
        assert path == candidate

    def test_check_worker_disk_space_sufficient(self, monkeypatch, tmp_path):
        """Sufficient space passes without error."""
        models_dir = tmp_path / "ollama_models"
        models_dir.mkdir()
        monkeypatch.setenv("OLLAMA_MODELS_DIR", str(models_dir))
        monkeypatch.setenv("OLLAMA_MIN_FREE_BYTES", "1000")
        monkeypatch.setattr(shutil, "disk_usage", lambda p: type("du", (), {"free": 10_000_000})())
        monkeypatch.setattr(model_commands, "_model_download_bytes", lambda m: 0)
        model_commands._check_worker_disk_space("unknown:model")

    def test_check_worker_disk_space_insufficient(self, monkeypatch, tmp_path):
        """Insufficient space raises RuntimeError."""
        models_dir = tmp_path / "ollama_models"
        models_dir.mkdir()
        monkeypatch.setenv("OLLAMA_MODELS_DIR", str(models_dir))
        monkeypatch.setenv("OLLAMA_MIN_FREE_BYTES", "1000")
        monkeypatch.setattr(shutil, "disk_usage", lambda p: type("du", (), {"free": 500})())
        monkeypatch.setattr(model_commands, "_model_download_bytes", lambda m: 0)
        with pytest.raises(RuntimeError, match="Insufficient free disk space"):
            model_commands._check_worker_disk_space("unknown:model")

    def test_check_worker_disk_space_uses_model_size(self, monkeypatch, tmp_path):
        """Required space is max of min_free and model download size."""
        models_dir = tmp_path / "ollama_models"
        models_dir.mkdir()
        monkeypatch.setenv("OLLAMA_MODELS_DIR", str(models_dir))
        monkeypatch.setenv("OLLAMA_MIN_FREE_BYTES", "1000")
        monkeypatch.setattr(shutil, "disk_usage", lambda p: type("du", (), {"free": 5000})())
        monkeypatch.setattr(model_commands, "_model_download_bytes", lambda m: 8000)
        with pytest.raises(RuntimeError, match="Insufficient free disk space"):
            model_commands._check_worker_disk_space("llama3.2:1b")

    def test_check_worker_disk_space_disk_usage_error_allows_pull(self, monkeypatch, tmp_path):
        """OSError from disk_usage allows the pull to proceed."""
        models_dir = tmp_path / "ollama_models"
        models_dir.mkdir()
        monkeypatch.setenv("OLLAMA_MODELS_DIR", str(models_dir))
        def _raise_oserror(p):
            raise OSError("permission denied")
        monkeypatch.setattr(shutil, "disk_usage", _raise_oserror)
        model_commands._check_worker_disk_space("unknown:model")

    def test_run_model_command_disk_space_failure_reports_failed(self, monkeypatch):
        """Disk space failure in _run_model_command reports FAILED status."""
        calls = []

        def _report(client, core, node_name, operation_id, status, phase,
                    progress, error=None):
            calls.append({"status": status, "phase": phase,
                          "progress": progress, "error": error})
            return False

        monkeypatch.setattr(model_commands, "_report_model_progress", _report)
        def _raise_runtime_error(m):
            raise RuntimeError("disk full")
        monkeypatch.setattr(model_commands, "_check_worker_disk_space", _raise_runtime_error)
        monkeypatch.setattr(worker_service.httpx, "Client", _FakeClient)
        _FakeClient.lines = []

        _run_model_command("http://core", "node",
                           {"operation_id": _op_id(), "action": "pull", "model": "m"},
                           {}, threading.Event())

        statuses = [c["status"] for c in calls]
        assert statuses == ["RUNNING", "FAILED"]
        assert "disk full" in calls[-1]["error"]

    def test_delete_404_reports_failed_not_completed(self, monkeypatch):
        """Ollama DELETE 404 for missing model reports FAILED with status code.

        Issue: When a model doesn't exist, Ollama returns 404. The worker must
        report FAILED with the 404 status and error message, not COMPLETED.
        """
        calls = []

        def _report(client, core, node_name, operation_id, status, phase,
                    progress, error=None):
            calls.append({"status": status, "phase": phase,
                          "progress": progress, "error": error})
            return False

        monkeypatch.setattr(model_commands, "_report_model_progress", _report)

        class _FakeDelete404Client:
            def __init__(self, *_args, **_kwargs):
                pass

            def request(self, method, url, *_args, **_kwargs):
                assert method == "DELETE"
                assert url.endswith("/api/delete")
                response = _FakeResponse({})
                response.status_code = 404
                response.text = '{"error": "model \"missing\" not found"}'
                return response

            def close(self):
                return None

        monkeypatch.setattr(worker_service.httpx, "Client", _FakeDelete404Client)
        _run_model_command("http://core", "node",
                           {"operation_id": _op_id(), "action": "delete", "model": "missing"},
                           {}, threading.Event())

        statuses = [c["status"] for c in calls]
        assert "COMPLETED" not in statuses, f"Expected no COMPLETED, got {statuses}"
        assert "FAILED" in statuses
        failed_call = next(c for c in calls if c["status"] == "FAILED")
        assert "404" in failed_call["error"], f"404 not in error: {failed_call['error']}"
        assert "not found" in failed_call["error"].lower()
        assert failed_call["phase"] == "delete"
