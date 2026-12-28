"""Tests for Telegram approval flow: script, storyboard, and video approval."""

import core.telegram.handlers as _owner_core_telegram_handlers
import importlib
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from core.models import JobStatus
from tests.telegram_patching import patch_telegram


def _make_job(status_str="SCRIPT_PENDING_APPROVAL", source="telegram:42",
              job_id="2026-000001"):
    status = JobStatus(status_str)
    return SimpleNamespace(
        job_id=job_id, topic="Test topic", character_id="did_samogon",
        status=status, source=source,
        script={"title": "Тест", "scenes": [
            {"prompt": "Кадр", "video_prompt": "Рух", "voiceover": "Текст", "duration": 5}
        ]}, output_path=None, approval_status="pending", approved=False, version=1,
        storyboard_revision_chat_id=None, storyboard_revision_version=None,
        script_revision_chat_id=None, script_revision_pending=False,
        video_revision_chat_id=None, video_revision_pending=False,
        video_versions=[], active_video_version=None,
        video_revisions=[], video_regenerating=False,
        active_task_ids={}, image_storyboard_task_ids={}, image_storyboard_task_versions={},
        image_storyboard_cancelled_task_owners={}, storyboards=[], active_storyboard_version=None,
        tts_active_task_ids={}, assembly_task_ids={}, publish_task_ids={},
        script_task_id=None, storyboard_task_id=None, stages={},
        model_dump=lambda **kw: {"job_id": job_id},
    )


class TestScriptApprovalKeyboard:
    def test_structure(self):
        from core.storyboard_telegram import script_keyboard
        kb = script_keyboard("2026-000001")
        rows = kb["inline_keyboard"]
        assert len(rows) == 2
        assert any("sc_ok" in b["callback_data"] for b in rows[0])
        assert any("sc_regen" in b["callback_data"] for b in rows[0])
        assert any("sc_edit" in b["callback_data"] for b in rows[1])
        assert any("sc_reject" in b["callback_data"] for b in rows[1])


class TestVideoApprovalKeyboard:
    def test_structure(self):
        from core.storyboard_telegram import video_approval_keyboard
        kb = video_approval_keyboard("2026-000001")
        rows = kb["inline_keyboard"]
        assert len(rows) == 2
        assert any("vid_ok" in b["callback_data"] for b in rows[0])
        assert any("vid_regen" in b["callback_data"] for b in rows[0])
        assert any("vid_edit" in b["callback_data"] for b in rows[1])
        assert any("vid_reject" in b["callback_data"] for b in rows[1])


class TestRenderScript:
    def test_produces_chunks(self):
        from core.storyboard_telegram import render_script
        script = {"title": "Заголовок", "description": "Опис",
                  "hashtags": ["tag1"], "scenes": [
                      {"prompt": "Кадр", "video_prompt": "Рух",
                       "voiceover": "Текст", "duration": 5}]}
        chunks = render_script(script, "2026-000001")
        assert len(chunks) >= 1
        assert "2026-000001" in chunks[0]

    def test_empty_script(self):
        from core.storyboard_telegram import render_script
        chunks = render_script({}, "2026-000001")
        assert len(chunks) >= 1


class TestScriptCallbackHandlers:
    def test_sc_ok_approves(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("SCRIPT_PENDING_APPROVAL")
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "update", lambda j, s, e: setattr(j, "status", s) or j)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "transition", lambda j, s, e: setattr(j, "status", s) or j)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "event", lambda j, e: j)
        dispatched = []
        monkeypatch.setattr("core.telegram.job_callbacks.executor",
                            SimpleNamespace(submit=lambda fn, job: dispatched.append(job.job_id)))
        cb = {"id": "cb-1", "data": "sc_ok:2026-000001", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_script_callback(cb, "42", "sc_ok", "2026-000001")
        assert job.status == JobStatus.SCRIPT_APPROVED and job.approval_status == "approved"
        assert dispatched == ["2026-000001"]
        assert "схвалено" in adapter.answer_callback.call_args[0][1]

    def test_sc_reject_cancels(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("SCRIPT_PENDING_APPROVAL")
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "update", lambda j, s, e: setattr(j, "status", s) or j)
        cb = {"id": "cb-2", "data": "sc_reject:2026-000001", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_script_callback(cb, "42", "sc_reject", "2026-000001")
        assert job.status.value == "CANCELLED"

    def test_sc_edit_sets_flag(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("SCRIPT_PENDING_APPROVAL")
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "event", lambda j, e: None)
        cb = {"id": "cb-3", "data": "sc_edit:2026-000001", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_script_callback(cb, "42", "sc_edit", "2026-000001")
        assert job.script_revision_chat_id == "42"
        assert job.script_revision_pending is True

    def test_sc_not_found(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {})
        cb = {"id": "cb-4", "data": "sc_ok:nope", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_script_callback(cb, "42", "sc_ok", "nope")
        assert adapter.answer_callback.called
        assert "не знайдено" in adapter.answer_callback.call_args[0][1]


class TestVideoCallbackHandlers:
    def test_vid_ok_approves(self, monkeypatch):
        from core.models import VideoVersion
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("VIDEO_PENDING_APPROVAL")
        job.active_video_version = 1
        job.video_versions = [VideoVersion(version=1, path="final/video-v1.mp4", sha256="abc")]
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "update", lambda j, s, e: setattr(j, "status", s) or j)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "transition", lambda j, s, e: setattr(j, "status", s) or j)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "event", lambda j, e: j)
        cb = {"id": "cb-1", "data": "vid_ok:2026-000001", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_video_callback(cb, "42", "vid_ok", "2026-000001")
        assert job.status.value == "READY"
        assert job.video_versions[0].approved is True

    def test_vid_reject_cancels(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("VIDEO_PENDING_APPROVAL")
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "update", lambda j, s, e: setattr(j, "status", s) or j)
        cb = {"id": "cb-2", "data": "vid_reject:2026-000001", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_video_callback(cb, "42", "vid_reject", "2026-000001")
        assert job.status.value == "CANCELLED"

    def test_vid_reject_stale_version_does_not_cancel_current_video(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("VIDEO_PENDING_APPROVAL")
        job.active_video_version = 2
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        cb = {"id": "cb-stale-reject", "data": "vid_reject:2026-000001:1",
              "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_video_callback(cb, "42", "vid_reject", "2026-000001:1")
        assert job.status.value == "VIDEO_PENDING_APPROVAL"
        assert "stale" in adapter.answer_callback.call_args[0][1].lower()

    def test_vid_edit_sets_flag(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("VIDEO_PENDING_APPROVAL")
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "event", lambda j, e: None)
        cb = {"id": "cb-3", "data": "vid_edit:2026-000001", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_video_callback(cb, "42", "vid_edit", "2026-000001")
        assert job.video_revision_chat_id == "42"
        assert job.video_revision_pending is True

    def test_vid_not_found(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {})
        cb = {"id": "cb-4", "data": "vid_ok:nope", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_video_callback(cb, "42", "vid_ok", "nope")
        assert adapter.answer_callback.called
        assert "не знайдено" in adapter.answer_callback.call_args[0][1]


class TestRevisionTextHandlers:
    @pytest.fixture(autouse=True)
    def allowed_chat(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "42")

    def test_script_revision_clears_flag(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("SCRIPT_PENDING_APPROVAL")
        job.script_revision_chat_id = "42"
        job.script_revision_pending = True
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "transition", lambda j, s, e: setattr(j, "status", s) or j)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "event", lambda j, e: None)
        msg = {"text": "Змінити заголовок", "chat": {"id": "42"}, "message_id": 1}
        _owner_core_telegram_handlers._handle_telegram_message("42", "1", "Змінити заголовок", msg)
        assert job.script_revision_chat_id is None
        assert job.script_revision_pending is False

    def test_video_revision_clears_flag(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("VIDEO_PENDING_APPROVAL")
        job.video_revision_chat_id = "42"
        job.video_revision_pending = True
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "transition", lambda j, s, e: setattr(j, "status", s) or j)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "event", lambda j, e: None)
        msg = {"text": "Змінити тривалість", "chat": {"id": "42"}, "message_id": 1}
        _owner_core_telegram_handlers._handle_telegram_message("42", "1", "Змінити тривалість", msg)
        assert job.video_revision_chat_id is None
        assert job.video_revision_pending is False

    @pytest.mark.parametrize("stage, status", [
        ("script", "CANCELLED"), ("script", "SCRIPT_APPROVED"),
        ("video", "CANCELLED"), ("storyboard", "CANCELLED"),
    ])
    def test_topic_is_not_captured_by_leftover_revision_request(self, monkeypatch, stage, status):
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        submitted = Mock()
        monkeypatch.setattr(_owner_core_telegram_handlers, "executor", submitted)
        monkeypatch.setattr("core.module.navigation.inactive_job_modules", lambda: [])
        monkeypatch.setattr("core.brand_store.list_brands", lambda: [{"id": "b1", "name": "Бренд"}])
        job = _make_job(status)
        setattr(job, f"{stage}_revision_chat_id", "42")
        setattr(job, f"{stage}_revision_pending", True)
        if stage == "storyboard":
            job.storyboard_revision_version = job.active_storyboard_version = 1
            job.storyboards = [SimpleNamespace(version=1, status="pending_approval")]
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        result = _owner_core_telegram_handlers._topic_operation(
            "42", "1", "Горілка з яблук", {"text": "Горілка з яблук"})
        assert result == {"status": "brand_selection", "brands": ["b1"]}
        assert job.status.value == status
        submitted.submit.assert_not_called()


class TestPipelineVideoApproval:
    def test_approve_video_transitions_to_ready(self):
        from unittest.mock import patch
        from core.pipeline import approve_video
        from core.models import VideoVersion
        job = _make_job("VIDEO_PENDING_APPROVAL")
        job.active_video_version = 1
        job.video_versions = [VideoVersion(version=1, path="final/video-v1.mp4", sha256="abc")]
        store = SimpleNamespace(
            lock=threading.RLock(),
            transition=lambda j, s, e: setattr(j, "status", s) or j,
            event=lambda j, e: j,
        )
        with patch("core.pipeline._progress"):
            result = approve_video(store, job, "telegram:42")
        assert result.status.value == "READY"
        assert job.video_versions[0].approved is True

    def test_approve_video_rejects_wrong_status(self):
        from core.pipeline import approve_video
        job = _make_job("SCRIPT_PENDING_APPROVAL")
        store = SimpleNamespace(lock=threading.RLock())
        with pytest.raises(ValueError, match="Cannot approve video"):
            approve_video(store, job, "telegram:42")

    def test_approve_video_rejects_stale_version(self):
        from core.pipeline import approve_video
        from core.models import VideoVersion
        job = _make_job("VIDEO_PENDING_APPROVAL")
        job.active_video_version = 2
        job.video_versions = [
            VideoVersion(version=1, path="final/video-v1.mp4", sha256="old"),
            VideoVersion(version=2, path="final/video-v2.mp4", sha256="new"),
        ]
        store = SimpleNamespace(
            lock=threading.RLock(),
            transition=lambda j, s, e: setattr(j, "status", s) or j,
        )
        with pytest.raises(ValueError, match="Stale video approval"):
            approve_video(store, job, "telegram:42", expected_version=1)


class TestCallbackIdempotency:
    def test_double_sc_ok_no_crash(self, monkeypatch):
        """A second sc_ok on an approved script is refused: no second approval, no dispatch."""
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("SCRIPT_PENDING_APPROVAL")
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "update", lambda j, s, e: setattr(j, "status", s) or j)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "transition", lambda j, s, e: setattr(j, "status", s) or j)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "event", lambda j, e: j)
        dispatched = []
        monkeypatch.setattr("core.telegram.job_callbacks.executor",
                            SimpleNamespace(submit=lambda fn, job: dispatched.append(job.job_id)))
        cb = {"id": "cb-1", "data": "sc_ok:2026-000001", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_script_callback(cb, "42", "sc_ok", "2026-000001")
        _owner_core_telegram_handlers._handle_script_callback(cb, "42", "sc_ok", "2026-000001")
        assert job.status == JobStatus.SCRIPT_APPROVED
        assert dispatched == ["2026-000001"]  # dispatched once
        first, second = (call[0][1] for call in adapter.answer_callback.call_args_list)
        assert "схвалено" in first and "Cannot approve script" in second

    def test_double_vid_ok_no_crash(self, monkeypatch):
        module = importlib.import_module("core.app")
        adapter = Mock()
        patch_telegram(monkeypatch, "TelegramAdapter", lambda: adapter)
        job = _make_job("READY")
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "jobs", {"2026-000001": job})
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "update", lambda j, s, e: setattr(j, "status", s) or j)
        monkeypatch.setattr(_owner_core_telegram_handlers.store, "transition", lambda j, s, e: setattr(j, "status", s) or j)
        cb = {"id": "cb-1", "data": "vid_ok:2026-000001", "message": {"chat": {"id": "42"}}}
        _owner_core_telegram_handlers._handle_video_callback(cb, "42", "vid_ok", "2026-000001")
        # The video is already approved (READY): the repeated approval is refused, state kept.
        assert job.status == JobStatus.READY
        assert "Cannot approve video" in adapter.answer_callback.call_args[0][1]
