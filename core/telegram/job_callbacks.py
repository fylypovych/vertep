"""Telegram job callbacks: brand/character selection, approval, publish, storyboard, script and video."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from fastapi import HTTPException

from adapters.telegram import TelegramAdapter
from core.api.job_helpers import (
    _prepare_and_dispatch,
)
from core import brand_store
from core.api.job_helpers.actions import await_revision, register_input, record_input_failure, revision_awaited
from core.configuration import (
    DefaultCharacterError,
    default_character_id,
)
from core.job_status_text import job_status_text
from core.models import (
    JobStatus,
)
from core.pipeline import _finalize_video_regenerate
from core.state import (
    _telegram_pending_brands,
    _telegram_pending_character,
    executor,
    logger,
    store,
)
from core.telegram_store import is_admin_chat

from .common import _admin_chat_ids


_ABS_PATH_RE = re.compile(r"(?<![:/])(?<!\w)(?:[A-Za-z]:[\\/]|/)[^\s'\";)]*")


def _sanitize_creation_error(error: Exception) -> str:
    from core.logging_config import secret_redact
    text = str(error) or "невідома помилка"
    text = secret_redact(text)
    text = _ABS_PATH_RE.sub("[path]", text)
    return text[:200]


def _modules_off_text() -> str:
    from core.module.navigation import inactive_job_modules
    return "Створення завдань недоступне: вимкнено модуль " + ", ".join(f"«{m}»" for m in inactive_job_modules()) + "."


def _handle_brand_selection(callback: dict, chat_id: str, brand_id: str) -> dict:
    from core.module.telegram_gateway import selection
    return selection(callback, chat_id, brand=brand_id)


_MODULE_UNAVAILABLE = object()


def _module_characters(brand_id: str):
    import httpx
    from core.module.gateway import call_module
    try:
        answer = call_module("characters", "GET", "/characters", {"brand_id": brand_id})
    except (httpx.HTTPError, ValueError):
        return _MODULE_UNAVAILABLE
    if answer is None:
        return _MODULE_UNAVAILABLE
    if answer[0] != 200 or not isinstance(answer[1], list):
        return _MODULE_UNAVAILABLE
    return [{"id": item["id"], "name": item.get("name") or item["id"]}
            for item in answer[1] if isinstance(item, dict) and item.get("id") and item.get("enabled", True)]


def _send_character_selection(chat_id: str, brand_id: str) -> dict:
    from modules.telegram.job_callbacks import characters
    choices = _module_characters(brand_id)
    text, keyboard, result = characters(None if choices is _MODULE_UNAVAILABLE else choices, brand_id)
    if not keyboard:
        return TelegramAdapter().send_message(chat_id, text)
    TelegramAdapter().send_message(chat_id, text, keyboard)
    return result


def _handle_approve_job(callback: dict, chat_id: str, job_id: str) -> dict:
    callback_id = str(callback.get("id", ""))
    job = store.jobs.get(job_id)
    if not job:
        return TelegramAdapter().answer_callback(callback_id, "Job not found")
    if job.approval_status == "approved":
        return TelegramAdapter().answer_callback(callback_id, f"{job_id} вже схвалено.")
    from core.api.jobs import approve_job
    if job.status != JobStatus.PENDING_APPROVAL:
        return TelegramAdapter().answer_callback(callback_id, "Завдання не очікує погодження")
    try:
        approve_job(job_id)
    except HTTPException as error:
        if error.status_code != 409:
            raise
        return TelegramAdapter().answer_callback(callback_id, "Завдання змінилося. Перегляньте й схваліть актуальну версію у вебпанелі.")
    channels = brand_store.list_channels(job.brand_id)
    from modules.telegram.job_callbacks import approved
    answer, text, keyboard = approved(job_id, job.brand_id,
                                      [(c.channel_id, c.channel_type, c.target) for c in channels if c.enabled])
    if keyboard:
        _notify_admins(text, keyboard)
    else:
        TelegramAdapter().send_message(chat_id, text)
    return TelegramAdapter().answer_callback(callback_id, answer)


def _notify_admins(text, keyboard=None):
    for chat in _admin_chat_ids():
        try:
            if keyboard:
                TelegramAdapter().send_message(chat, text, keyboard)
            else:
                TelegramAdapter().send_message(chat, text)
        except Exception:
            logger.warning("Telegram admin notification failed")


def _handle_reject_job(callback: dict, chat_id: str, job_id: str) -> dict:
    callback_id = str(callback.get("id", ""))
    job = store.jobs.get(job_id)
    if not job:
        return TelegramAdapter().answer_callback(callback_id, "Job not found")
    from core.api.jobs import cancel_job
    if job.status != JobStatus.PENDING_APPROVAL:
        return TelegramAdapter().answer_callback(callback_id, "Завдання не очікує погодження")
    cancel_job(job_id)
    return TelegramAdapter().answer_callback(callback_id, f"{job_id} відхилено")


def _handle_publish_channel(callback: dict, chat_id: str, payload: str) -> dict:
    callback_id = str(callback.get("id", ""))
    channel_id, _, job_id = payload.partition(":")
    job = store.jobs.get(job_id)
    if not job:
        return TelegramAdapter().answer_callback(callback_id, "Job not found")
    channel = brand_store.get_channel(channel_id)
    if not channel or channel.brand_id != job.brand_id:
        return TelegramAdapter().answer_callback(callback_id, "Канал не знайдено")
    from modules.telegram.job_callbacks import published
    result = _publish_to_channel(job, channel)
    return TelegramAdapter().answer_callback(callback_id, published(channel.channel_type, channel.target, result))


def _handle_publish_all(callback: dict, chat_id: str, job_id: str) -> dict:
    callback_id = str(callback.get("id", ""))
    job = store.jobs.get(job_id)
    if not job:
        return TelegramAdapter().answer_callback(callback_id, "Job not found")
    channels = [ch for ch in brand_store.list_channels(job.brand_id) if ch.enabled]
    from modules.telegram.job_callbacks import publication_summary
    deliveries = [(ch.channel_type, ch.target, _publish_to_channel(job, ch).get("status")) for ch in channels]
    answer, text = publication_summary(job_id, deliveries)
    _notify_admins(text)
    return TelegramAdapter().answer_callback(callback_id, answer)


def _publish_to_channel(job, channel) -> dict:
    # Repeated/cross-device callbacks must not race the durable per-channel map.
    from core.api.job_helpers.publish import publish_exact_channel
    with store.lock:
        return publish_exact_channel(store, job, channel)


def _send_approval_request(job) -> None:
    from modules.telegram.menus import approval_request
    text, keyboard = approval_request(job.job_id, job.brand_id, job.topic, job.source)
    _notify_admins(text, keyboard)


def _save_telegram_attachments(job, message: dict, root: Path) -> None:
    attachments = {key: message.get(key) for key in ("photo", "video", "document", "audio") if message.get(key)}
    if attachments:
        reference = root / job.job_id / "references" / "telegram.json"
        reference.parent.mkdir(parents=True, exist_ok=True)
        reference.write_text(json.dumps(attachments, ensure_ascii=False, indent=2), encoding="utf-8")
        register_input(job, root, reference, workflow="telegram:webhook")
    adapter = TelegramAdapter()
    file_ids = []
    if message.get("photo"):
        file_ids.append(message["photo"][-1].get("file_id"))
    for key in ("video", "document", "audio"):
        if message.get(key):
            file_ids.append(message[key].get("file_id"))
    if adapter.configured():
        for file_id in filter(None, file_ids):
            try:
                data, filename = adapter.download_file(file_id, int(os.getenv("TELEGRAM_MAX_FILE_BYTES", "26214400")))
                downloaded = root / job.job_id / "references" / Path(filename).name
                if downloaded.exists():
                    downloaded = downloaded.with_name(f"{downloaded.stem}-{hashlib.sha256(data).hexdigest()[:8]}{downloaded.suffix}")
                downloaded.write_bytes(data)
                register_input(job, root, downloaded, workflow="telegram:download")
            except Exception as error:
                record_input_failure(job, error)


def _create_job_from_telegram(pending: dict, brand_id: str, character_id: str | None = None,
                              target_duration: int | None = None):
    text = pending["text"]
    source_id = pending["source_id"]
    message = pending["message"]
    chat_id = message.get("chat", {}).get("id", "unknown")
    if character_id is None:
        try:
            character_id = default_character_id("TELEGRAM_DEFAULT_CHARACTER")
        except DefaultCharacterError as error:
            raise HTTPException(422, str(error)) from error
    source = f"telegram:{chat_id}:{source_id or 'unknown'}"
    if source_id and store.repository.has_telegram_update(chat_id, source_id):
        existing = next((job for job in store.jobs.values() if job.source == source), None)
        if existing:
            return existing
    for existing in store.jobs.values():
        if existing.source == source:
            return existing
    from core.module.navigation import inactive_job_modules
    if inactive_job_modules():
        raise HTTPException(503, _modules_off_text())
    from core.system_state import jobs_may_be_created
    if not jobs_may_be_created():
        raise HTTPException(503, "Створення завдань тимчасово вимкнено поточним станом системи. Спробуйте пізніше.")
    from core.api.jobs import create_job_record
    from core.models import JobCreate
    try:
        request = JobCreate(topic=text, character_id=character_id, brand_id=brand_id, source=source,
                            target_duration=target_duration,
                            priority=int(os.getenv("TELEGRAM_DEFAULT_PRIORITY", "5")))
    except ValueError as error:
        raise HTTPException(422, "Перевірте тему, бренд, персонажа й пріоритет завдання.") from error
    job = create_job_record(request, defer_dispatch=True)
    if source_id:
        store.repository.record_telegram_update(chat_id, source_id, message)
    if pending.get("attachments"):
        _save_telegram_attachments(job, message, store.root)
    return job


def _handle_storyboard_callback(callback: dict, chat_id: str, action: str, payload: str) -> dict:
    from modules.telegram.job_callbacks import stage_answer
    callback_id = str(callback.get("id", ""))
    raw = payload
    job_id, separator, rest = raw.partition(":")
    if not separator:
        return TelegramAdapter().answer_callback(callback_id, "Некоректна версія розкадровки")
    parts = rest.split(":")
    if not parts[0].isdigit():
        return TelegramAdapter().answer_callback(callback_id, "Некоректна версія розкадровки")
    version = int(parts[0])
    image_version = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    scene_index = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
    from core.storyboard import StoryboardService
    service = StoryboardService(store)
    try:
        if action == "sb_ok":
            current = store.jobs.get(job_id)
            sb = next((s for s in current.storyboards if s.version == version), None) if current else None
            if sb and sb.image_status != "approved":
                from core.storyboard import StoryboardConflict
                raise StoryboardConflict("Спершу схваліть превʼю кнопкою «🖼️ Схвалити превʼю», потім натисніть «✅ Схвалити».")
            job = service.approve(job_id, version, f"telegram:{chat_id}", expected_image_version=image_version)
            executor.submit(_prepare_and_dispatch, job)
        elif action == "sb_reject":
            service.reject(job_id, version, f"telegram:{chat_id}")
        elif action == "sb_edit":
            job = store.jobs.get(job_id)
            if not job or job.active_storyboard_version != version:
                from core.storyboard import StoryboardConflict
                raise StoryboardConflict("Версія розкадровки вже неактуальна")
            if revision_awaited(job, "storyboard"):
                from core.storyboard import StoryboardConflict
                raise StoryboardConflict("Правки до розкадровки вже очікують на повідомлення")
            await_revision(job, "storyboard", chat_id, version)
        elif action == "sb_img_ok":
            job = service.approve_images(job_id, version, f"telegram:{chat_id}", expected_image_version=image_version)
            executor.submit(_prepare_and_dispatch, job)
        elif action == "sb_img_regen":
            service.request_image_revision(job_id, version, f"telegram:{chat_id}", None, None, expected_image_version=image_version)
        elif action == "sb_img_edit":
            job = store.jobs.get(job_id)
            if not job or job.active_storyboard_version != version:
                from core.storyboard import StoryboardConflict
                raise StoryboardConflict("Версія розкадровки вже неактуальна")
            if revision_awaited(job, "storyboard") and job.storyboard_image_revision_pending:
                from core.storyboard import StoryboardConflict
                raise StoryboardConflict("Правки до превʼю вже очікують на повідомлення")
            await_revision(job, "storyboard", chat_id, version, images=True)
        elif action == "sb_img_scene":
            service.request_image_revision(job_id, version, f"telegram:{chat_id}", [scene_index] if scene_index else None, None, expected_image_version=image_version)
        else:
            executor.submit(_regenerate_storyboard_and_notify, job_id, version, chat_id)
        return _answer_in_chat(callback_id, chat_id, stage_answer(action, job_id, version, scene_index))
    except KeyError:
        return _answer_in_chat(callback_id, chat_id, "Job або розкадровку не знайдено")
    except Exception as error:
        from core.storyboard import StoryboardConflict
        if isinstance(error, StoryboardConflict):
            return _answer_in_chat(callback_id, chat_id, f"⚠️ {error}")
        raise


def _answer_in_chat(callback_id: str, chat_id: str, text: str) -> dict:
    # A callback answer is only a brief popup: the outcome also stays in the chat.
    adapter = TelegramAdapter()
    result = adapter.answer_callback(callback_id, text)
    adapter.send_message(chat_id, text)
    return result


def _handle_script_callback(callback: dict, chat_id: str, action: str, payload: str) -> dict:
    from modules.telegram.job_callbacks import stage_answer
    callback_id = str(callback.get("id", ""))
    job_id = payload
    job = store.jobs.get(job_id)
    if not job:
        return TelegramAdapter().answer_callback(callback_id, "Job не знайдено")
    from core.knowledge_context import KnowledgeRightsBlocked, KnowledgeVerificationUnavailable
    from core.pipeline import approve_script, queue_script_regeneration
    try:
        if action == "sc_ok":
            job = approve_script(store, job, f"telegram:{chat_id}")
            executor.submit(_prepare_and_dispatch, job)
        elif action == "sc_edit":
            if job.status not in {JobStatus.SCRIPT_PENDING_APPROVAL, JobStatus.SCRIPT_REVISION_REQUESTED}:
                raise ValueError(f"Сценарій не очікує правок (status={job.status.value})")
            if revision_awaited(job, "script"):
                raise ValueError("Правки до сценарію вже очікують на повідомлення")
            await_revision(job, "script", chat_id)
        elif action == "sc_regen":
            if job.status in {JobStatus.SCRIPT_REVISION_REQUESTED, JobStatus.SCRIPT_PENDING_APPROVAL}:
                # A regeneration click is a queued attempt, not a request for
                # another human decision. Dispatch only after the queue state.
                job = queue_script_regeneration(
                    store, job, from_approval=True, actor=f"telegram:{chat_id}"
                )
                executor.submit(_prepare_and_dispatch, job)
            else:
                return TelegramAdapter().answer_callback(callback_id, f"Неможливо перегенерувати: {job_status_text(job.status)}")
        elif action == "sc_reject":
            if job.status != JobStatus.SCRIPT_PENDING_APPROVAL:
                raise ValueError(f"Cannot reject script in status {job.status.value}")
            from core.api.jobs import cancel_job
            cancel_job(job_id)
        return TelegramAdapter().answer_callback(callback_id, stage_answer(action, job_id))
    except KnowledgeRightsBlocked:
        return TelegramAdapter().answer_callback(callback_id, "Дозвіл на повторне використання матеріалів відкликано.")
    except KnowledgeVerificationUnavailable:
        return TelegramAdapter().answer_callback(callback_id, "Перевірка дозволів на матеріали недоступна.")
    except ValueError as error:
        return TelegramAdapter().answer_callback(callback_id, str(error))


def _handle_video_callback(callback: dict, chat_id: str, action: str, payload: str) -> dict:
    from modules.telegram.job_callbacks import stage_answer
    callback_id = str(callback.get("id", ""))
    parts = payload.split(":", 1)
    job_id = parts[0]
    expected_version = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    job = store.jobs.get(job_id)
    if not job:
        return TelegramAdapter().answer_callback(callback_id, "Job не знайдено")
    source_parts = str(job.source or "").split(":")
    source_chat_id = source_parts[1] if len(source_parts) >= 2 and source_parts[0] == "telegram" else None
    if source_chat_id is not None and source_chat_id != chat_id:
        if action in {"vid_ok", "vid_reject", "vid_edit", "vid_regen"}:
            return TelegramAdapter().answer_callback(callback_id, "Доступ заборонено: chat не є власником job")
    if not is_admin_chat(chat_id) and source_chat_id != chat_id:
        return TelegramAdapter().answer_callback(callback_id, "Доступ заборонено: лише для адміністраторів.")
    from core.pipeline import approve_video, claim_video_regeneration, request_video_revision
    try:
        if action == "vid_ok":
            job = approve_video(store, job, f"telegram:{chat_id}", expected_version=expected_version)
        elif action == "vid_edit":
            if job.status != JobStatus.VIDEO_PENDING_APPROVAL:
                raise ValueError(f"Відео не очікує правок (status={job.status.value})")
            if revision_awaited(job, "video"):
                raise ValueError("Правки до відео вже очікують на повідомлення")
            await_revision(job, "video", chat_id)
        elif action == "vid_regen":
            if job.video_regenerating:
                return TelegramAdapter().answer_callback(callback_id, "🔄 Відео вже генерується")
            if job.status == JobStatus.VIDEO_PENDING_APPROVAL:
                job = request_video_revision(store, job, "regenerate", f"telegram:{chat_id}")
            elif job.status != JobStatus.VIDEO_REVISION_REQUESTED:
                text = f"Неможливо перегенерувати: {job_status_text(job.status)}"
                return TelegramAdapter().answer_callback(callback_id, text)
            try:
                claim_video_regeneration(store, job, f"telegram:{chat_id}")
            except ValueError:
                return TelegramAdapter().answer_callback(callback_id, "🔄 Відео вже генерується")
            executor.submit(_finalize_video_regenerate, job)
        elif action == "vid_reject":
            if expected_version is not None and expected_version != job.active_video_version:
                raise ValueError(f"Stale video rejection: expected v{expected_version}, active is v{job.active_video_version}")
            if job.status != JobStatus.VIDEO_PENDING_APPROVAL:
                raise ValueError(f"Cannot reject video in status {job.status.value}")
            from core.api.jobs import cancel_job
            cancel_job(job_id)
        return TelegramAdapter().answer_callback(callback_id, stage_answer(action, job_id))
    except ValueError as error:
        return TelegramAdapter().answer_callback(callback_id, str(error))


def _start_job(job) -> None:
    """Start a new Telegram job the way the Web UI does: script first, storyboard after approval."""
    if job.status == JobStatus.NEW:
        executor.submit(_prepare_and_dispatch, job)


def _regenerate_script_and_notify(job_id: str, chat_id: str, revision: str | None = None) -> None:
    """Regenerate script after revision request from Telegram."""
    try:
        from core.pipeline import regenerate_script
        job = store.jobs.get(job_id)
        if not job:
            return
        regenerate_script(store, job, revision)
    except Exception as error:
        logger.error("Script regeneration failed: %s", error, extra={"job_id": job_id})
        try:
            TelegramAdapter().send_message(chat_id, f"❌ Помилка перегенерації сценарію {job_id}: {error}")
        except Exception:
            pass


def _regenerate_storyboard_and_notify(job_id: str, version: int, chat_id: str,
                                      revision: str | None = None) -> None:
    from core.storyboard import StoryboardService
    try:
        StoryboardService(store).regenerate(
            job_id, version, f"telegram:{chat_id}", revision
        )
    except Exception as error:
        logger.error("Storyboard regeneration failed: %s", error, extra={"job_id": job_id})
        try:
            TelegramAdapter().send_message(chat_id, f"❌ Не вдалося оновити розкадровку {job_id}: {error}")
        except Exception:
            pass
def _handle_character_selection(callback: dict, chat_id: str, character_id: str) -> dict:
    from core.module.telegram_gateway import selection
    return selection(callback, chat_id, character=character_id)


def _handle_duration_selection(callback: dict, chat_id: str, seconds: str) -> dict:
    from core.module.telegram_gateway import selection
    return selection(callback, chat_id, duration=seconds)
