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
