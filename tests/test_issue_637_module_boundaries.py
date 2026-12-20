"""Lifecycle and state boundaries for the bundled Telegram module."""
import ast
from pathlib import Path
from threading import Event


def test_telegram_does_not_mutate_jobs():
    for package in ("core/telegram", "modules/telegram"):
        for path in Path(package).glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    assert ast.unparse(node.func) not in {"store.create", "store.update", "store.event"}, path
                if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
                    assert not ast.unparse(node.value).endswith("job"), (path, node.lineno)


def test_configured_bot_installs_once_and_respects_deactivation(tmp_path, monkeypatch):
    from core.module.telegram import enabled
    from core.workflow.runtime import module_runtime
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("VERTEP_MODULE_LIFECYCLE_ROOT", str(tmp_path / "lifecycle"))
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "24,42")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr("adapters.telegram._integration_secret", lambda name: None)
    assert not enabled(migrate=True)
    lifecycle = module_runtime().lifecycle
    assert lifecycle.record("telegram") is None
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    assert enabled(migrate=True)
    assert enabled(migrate=True)
    from core.telegram_store import get_allowed_chat_ids
    assert {"24", "42"} <= get_allowed_chat_ids()
    lifecycle.deactivate("telegram")
    assert not enabled(migrate=True)
    from core.api.telegram import telegram_webhook
    from fastapi import HTTPException, Request
    import pytest
    monkeypatch.setenv("TELEGRAM_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "test")
    request = Request({"type": "http", "headers": [(b"x-telegram-bot-api-secret-token", b"test")]})
    with pytest.raises(HTTPException) as exc:
        telegram_webhook({}, request)
    assert exc.value.status_code == 503
    lifecycle.activate("telegram")
    assert enabled()


def test_single_polling_owner_reloads_offset_after_handoff(tmp_path, monkeypatch):
    from modules.telegram.polling import TelegramPollingService
    path = tmp_path / "offset.json"
    first, second = [TelegramPollingService("test-token", lambda _: None, path) for _ in range(2)]
    entered, successor, release = Event(), Event(), Event()

    def poll(service):
        if service is first:
            entered.set()
            release.wait(5)
            first._save_offset_data(101)
        else:
            successor.set()

    monkeypatch.setattr(TelegramPollingService, "_poll", poll)
    try:
        first.start()
        assert entered.wait(3)
        second.start()
        assert not successor.wait(0.2)
        release.set()
        assert successor.wait(3)
        assert second.offset == 101
    finally:
        release.set()
        first.stop()
        second.stop()


def test_brand_migration_reports_unreadable_profile(monkeypatch, tmp_path):
    from core import brand_store
    from core.state import store
    monkeypatch.setattr(brand_store, "_root", lambda: tmp_path)
    monkeypatch.setattr(brand_store, "module_active", lambda: True)
    monkeypatch.setattr(brand_store, "_module", lambda *args, **kwargs: {"skipped": []})
    monkeypatch.setattr(store.repository, "list_channels", lambda: [])
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "brand.json").write_text("{")
    skipped = brand_store.migrate_to_module()["skipped"]
    assert skipped[0]["brand"] == "broken" and skipped[0]["reason"]


def test_offline_registry_blocks_stale_profiles(monkeypatch, tmp_path):
    import pytest
    from core import brand_store, configuration, character_references
    from core.module import gateway

    monkeypatch.setattr(gateway, "call_module", lambda *args, **kwargs: None)
    monkeypatch.setattr(gateway, "module_registered", lambda module: True)
    with pytest.raises(ValueError, match="Characters module is unavailable"):
        configuration.load_character(tmp_path, "offline")
    with pytest.raises(ValueError, match="Characters module is unavailable"):
        character_references._module_get("/characters/offline/references")
    with pytest.raises(brand_store.BrandStoreError) as error:
        brand_store.list_brands()
    assert error.value.status == 503


def test_accepted_job_keeps_generation_inputs_after_restart(tmp_path, monkeypatch):
    import pytest
    from core import brand_store, configuration
    from core.pipeline import JobStore, _load_character_prompt
    from core.repository import MemoryRepository
    from core.api.job_helpers.dispatch import _load_character_voice

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setattr(brand_store, "get_brand", lambda _: {"name": "Original", "publishing": {"key": "private"}})
    profile = configuration.CharacterConfig(id="demo", name="Test", system_prompt="Original prompt",
                                            voice={"provider": "test"}, publishing={"key": "private"})
    store = JobStore(str(tmp_path / "jobs"), MemoryRepository())
    job = store.create("Test", "demo", 1, profile=profile)
    path = configuration.job_profile_path(job)
    assert "private" not in path.read_text()
    monkeypatch.setattr(brand_store, "get_brand", lambda _: pytest.fail("live brand read"))
    monkeypatch.setattr(configuration, "load_character", lambda *_: pytest.fail("live profile read"))
    restored = type(job).model_validate_json(job.model_dump_json())
    assert _load_character_prompt(restored)[0] == "Original prompt"
    assert _load_character_voice(restored).voice == {"provider": "test"}
    assert configuration.job_brand(restored) == {"name": "Original"}
    assert store.delete(job.job_id)
    assert not path.exists()


def test_failed_telegram_notification_does_not_log_the_bot_token(caplog):
    from modules.telegram.dialogs import deliver_notifications

    token = "123456789:" + "A" * 35

    class Adapter:
        def send_message(self, *_):
            raise RuntimeError(f"Client error for url 'https://api.telegram.org/bot{token}/sendMessage'")

    acknowledged = []
    deliver_notifications(Adapter(), [{"chat_id": "1", "message": "x", "notification_id": "n"}], acknowledged.append)
    assert "delivery failed" in caplog.text
    assert token not in caplog.text
    assert acknowledged == []


def test_gateway_never_accepts_module_supplied_authority(monkeypatch, tmp_path):
    import pytest
    from unittest.mock import Mock
    from fastapi import HTTPException
    from core.module import gateway, telegram_gateway
    from core.telegram import handlers

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    adapter, effect = Mock(), Mock()
    monkeypatch.setattr(handlers, "TelegramAdapter", lambda: adapter)
    monkeypatch.setattr(handlers, "_handle_system_callback", effect)
    monkeypatch.setattr(handlers, "is_allowed_chat", lambda chat: True)
    monkeypatch.setattr(handlers, "is_admin_chat", lambda chat: chat == "77")
    event = {"message": {"chat": {"id": 13}}, "data": "sys_restart_core_confirm", "id": "test-boundary"}
    telegram_gateway.callback(event)
    effect.assert_not_called()
    event["message"]["chat"]["id"] = 77
    telegram_gateway.callback(event)
    telegram_gateway.callback(event)
    effect.assert_called_once_with(event, "77", "sys_restart_core_confirm", "")
    with monkeypatch.context() as patch:
        patch.setattr(gateway, "telegram_route", lambda event: "/callbacks/system")
        telegram_gateway.callback({**event, "data": "approve:other", "id": "forged"})
        effect.assert_called_once()
    with monkeypatch.context() as patch:
        def tampered(*args, **kwargs):
            assert kwargs["env"] == {}
            return Mock(stdout='{"route":"/callbacks/system","chat_id":"77"}')
        patch.setattr("subprocess.run", tampered)
        with pytest.raises(HTTPException) as exc:
            gateway.telegram_route({"action": "approve"})
        assert exc.value.status_code == 403


def test_gateway_rejects_an_unoffered_brand_and_other_chats_jobs(monkeypatch):
    from unittest.mock import Mock
    from types import SimpleNamespace
    from core.module import telegram_gateway
    from core.telegram import handlers, job_callbacks

    adapter = Mock()
    for target in (handlers, job_callbacks):
        monkeypatch.setattr(target, "TelegramAdapter", lambda: adapter)
    monkeypatch.setattr(handlers, "is_allowed_chat", lambda chat: chat == "24")
    monkeypatch.setattr(handlers, "is_admin_chat", lambda chat: False)
    monkeypatch.setattr(job_callbacks, "_telegram_pending_brands", {"24": {"offered_brands": ["own"]}})
    monkeypatch.setattr(job_callbacks, "_telegram_pending_character", {})
    telegram_gateway.callback({"id": "forged", "message": {"chat": {"id": 24}}, "data": "select_brand:other"})
    assert not job_callbacks._telegram_pending_character
    monkeypatch.setattr(handlers.store, "jobs", {"other": SimpleNamespace(source="telegram:42:1", topic="private")})
    telegram_gateway.message("24", "3", "/jobs", {})
    adapter.send_message.assert_called_with("24", "Завдань немає")


def test_job_image_task_uses_accepted_references_with_modules_off(monkeypatch, tmp_path):
    import hashlib
    from core import brand_store, configuration, character_references
    from core.api.job_helpers.scene_tasks import reference_task_fields
    from core.module import gateway
    from core.pipeline import JobStore
    from core.repository import MemoryRepository

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setattr(brand_store, "get_brand", lambda _: {"name": "Brand"})
    data = b"original-image"
    digest = hashlib.sha256(data).hexdigest()
    def module(name, method, route, **kwargs):
        if route.endswith("/references"):
            return 200, [{"filename": "face.png", "sha256": digest}]
        if route.endswith("/face.png"):
            return 200, data
        raise AssertionError(route)
    monkeypatch.setattr(gateway, "call_module", module)
    store = JobStore(str(tmp_path / "jobs"), MemoryRepository())
    job = store.create("Test", "demo", 1, profile=configuration.CharacterConfig(id="demo", name="Original"))
    monkeypatch.setattr(gateway, "call_module", lambda *a, **k: None)
    restored = type(job).model_validate_json(job.model_dump_json())
    fields = reference_task_fields("demo", "workflows/image/demo.json", "image", job=restored)
    assert fields["character_references"] == [{"filename": "face.png", "sha256": digest}]
    assert character_references.job_reference_bytes(restored, "face.png") == data
    assert character_references.job_reference_bytes(restored, "../secret") is None
    assert store.delete(job.job_id)
    assert not configuration.job_profile_path(job).with_suffix(".refs").exists()


def test_bundled_telegram_menus_have_no_core_or_adapter_imports():
    for name in ("menus", "handlers", "job_callbacks"):
        path = Path("modules/telegram") / f"{name}.py"
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in {"core", "adapters"}
            if isinstance(node, ast.Import):
                assert not any(item.name.split(".")[0] in {"core", "adapters"} for item in node.names)
    for path in [*Path("core/telegram").glob("*.py"), Path("core/storyboard_telegram.py")]:
        assert "callback_data" not in path.read_text(), path


def test_real_polling_process_keeps_credentials_and_offset_in_core(tmp_path, monkeypatch):
    import json
    import os
    from core.module.telegram_polling import PollingGateway
    from core.telegram import handlers
    from unittest.mock import Mock

    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "42")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    transport = Mock()
    monkeypatch.setattr(handlers, "TelegramAdapter", lambda: transport)
    committed, release = Event(), Event()
    path = tmp_path / "offset.json"
    poll = PollingGateway("test-token", handlers._process_telegram_update, path)
    monkeypatch.setattr(poll, "_delete_webhook", lambda: None)
    def updates():
        if poll.offset:
            committed.set()
            release.wait(5)
            return []
        return [{"update_id": 121, "message": {"chat": {"id": 42}, "message_id": 1, "text": "/start"}}]
    monkeypatch.setattr(poll, "_get_updates", updates)
    poll.start()
    try:
        assert committed.wait(8)
        process = poll.process
        assert process.pid != os.getpid()
        assert "test-token" not in repr(process.args)
        if Path("/proc/self/environ").exists():
            assert b"test-token" not in Path(f"/proc/{process.pid}/environ").read_bytes()
        assert json.loads(path.read_text())["offset"] == 122
        assert "Vertep Bot" in transport.send_message.call_args.args[1]
        transport.send_message.assert_called_once()
    finally:
        release.set()
        poll.stop()
    assert process.poll() is not None


def test_polling_gateway_rejects_replaced_update_and_premature_commit(tmp_path, monkeypatch):
    from io import StringIO
    from types import SimpleNamespace
    from unittest.mock import Mock
    import pytest
    from core.module.telegram_polling import PollingGateway

    action = Mock()
    service = PollingGateway("test-token", action, tmp_path / "offset.json")
    service._running = True
    monkeypatch.setattr(service, "_delete_webhook", lambda: None)
    monkeypatch.setattr(service, "_get_updates", lambda: [{"update_id": 2}])
    for packet in ('{"route":"/updates/dispatch","update_id":3}', '{"route":"/updates/commit"}',
                   '{"route":"/updates/dispatch","update_id":2,"chat_id":77}'):
        stream = '{"route":"/updates/open"}\n{"route":"/updates/next"}\n' + packet + '\n'
        with pytest.raises(PermissionError):
            service._serve(SimpleNamespace(stdout=StringIO(stream), stdin=StringIO()))
    action.assert_not_called()
    assert not service.offset_file.exists()


def test_bundled_bot_follows_release_and_restores_data(tmp_path, monkeypatch):
    from core.module import lifecycle as packages
    from core.module.telegram import enabled
    from core.workflow.runtime import module_runtime
    from core.telegram_store import get_allowed_chat_ids, save_telegram_settings

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv("VERTEP_MODULE_LIFECYCLE_ROOT", str(tmp_path / "lifecycle"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.delenv("TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    monkeypatch.setattr("adapters.telegram._integration_secret", lambda name: None)
    save_telegram_settings(allowed_chat_ids=["42"], admin_chat_ids=["42"])
    lifecycle = module_runtime().lifecycle
    current = packages.bundled_manifest
    # Bundled versions follow the running release. Separate signed updates are disallowed.
    def previous(name):
        manifest = current(name)
        return {**manifest, "version": "0.0.0.1"} if name == "telegram" else manifest

    monkeypatch.setattr(packages, "bundled_manifest", previous)
    assert enabled(migrate=True)
    data = lifecycle.data_dir("telegram") / "files/probe"
    data.write_bytes(b"persist")
    for lookup in (current, previous, current):
        monkeypatch.setattr(packages, "bundled_manifest", lookup)
        assert enabled(migrate=True)
        assert lifecycle.record("telegram")["version"] == lookup("telegram")["version"]
        assert data.read_bytes() == b"persist"
        assert "42" in get_allowed_chat_ids()
    lifecycle.deactivate("telegram")
    assert not enabled(migrate=True)
    result = lifecycle.uninstall("telegram", confirmed=True)
    assert not enabled(migrate=True)
    lifecycle.restore_archive(lifecycle.root / "archives" / result["archive"])
    assert data.read_bytes() == b"persist"
    assert not enabled()
    lifecycle.activate("telegram")
    assert enabled()


def test_approval_from_gateway_and_panel_has_the_same_job_event(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from fastapi.testclient import TestClient
    from core.app import app
    from core.models import JobStatus
    from core.state import store
    from core.telegram import handlers, job_callbacks

    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_IDS", "42")
    monkeypatch.setattr(job_callbacks, "TelegramAdapter", Mock)
    monkeypatch.setattr(handlers, "TelegramAdapter", Mock)
    first, second = [store.create("approval", "demo", 1) for _ in range(2)]
    try:
        for item in (first, second):
            store.update(item, JobStatus.PENDING_APPROVAL, "Awaiting approval")
        response = TestClient(app).post(f"/api/jobs/{first.job_id}/approve")
        assert response.status_code == 200, response.text
        callback = {"id": "test-approval", "message": {"chat": {"id": "42"}}, "data": f"approve:{second.job_id}"}
        handlers._handle_telegram_callback(callback)
        handlers._handle_telegram_callback(callback)
        for item in (first, second):
            assert item.status == JobStatus.READY and item.approved
            assert item.approval_status == "approved"
            assert [e.message for e in item.event_log].count("JOB APPROVED") == 1
    finally:
        store.delete(first.job_id)
        store.delete(second.job_id)
