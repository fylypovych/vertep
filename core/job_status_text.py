"""Plain Ukrainian wording of job and scene statuses for chat messages."""

from __future__ import annotations

from enum import Enum

JOB_STATUS_TEXT = {
    "NEW": "🆕 Завдання створено",
    "WAITING_FOR_SYSTEM": "⏳ Чекаю, поки система буде готова",
    "SCRIPT_QUEUED": "⏳ Сценарій у черзі",
    "SCRIPT_GENERATING": "✍️ Пишу сценарій…",
    "SCRIPTING": "✍️ Пишу сценарій…",
    "SCRIPT_READY": "📝 Сценарій готовий",
    "SCRIPT_PENDING_APPROVAL": "📝 Сценарій готовий — перегляньте й схваліть",
    "SCRIPT_REVISION_REQUESTED": "✏️ Вношу правки до сценарію…",
    "SCRIPT_APPROVED": "✅ Сценарій схвалено — готую розкадровку…",
    "SCRIPT_FAILED": "❌ Не вдалося згенерувати сценарій",
    "STORYBOARD_QUEUED": "⏳ Розкадровка в черзі",
    "STORYBOARD_GENERATING": "🎞️ Готую розкадровку…",
    "STORYBOARD_PENDING_APPROVAL": "🎞️ Розкадровка готова — перегляньте й схваліть",
    "STORYBOARD_READY": "🎞️ Розкадровка готова — перегляньте й схваліть",
    "STORYBOARD_REVISION_REQUESTED": "✏️ Вношу правки до розкадровки…",
    "STORYBOARD_APPROVED": "✅ Розкадровку схвалено",
    "STORYBOARD_REJECTED": "❌ Розкадровку відхилено",
    "STORYBOARD_FAILED": "❌ Не вдалося згенерувати розкадровку",
    "ASSET_GENERATION": "🖼️ Генерую кадри сцен…",
    "ASSETS_READY": "🖼️ Кадри сцен готові",
    "TTS_GENERATING": "🎙️ Озвучую сцени…",
    "TTS_READY": "🎙️ Озвучку готово",
    "VIDEO_GENERATION": "🎥 Генерую відео…",
    "ASSEMBLY": "🎬 Монтую ролик…",
    "VIDEO_READY": "🎬 Ролик готовий",
    "VIDEO_PENDING_APPROVAL": "🎬 Ролик готовий — перегляньте й схваліть",
    "VIDEO_REVISION_REQUESTED": "✏️ Вношу правки до ролика…",
    "VIDEO_APPROVED": "✅ Ролик схвалено",
    "VIDEO_FAILED": "❌ Не вдалося зробити ролик",
    "PENDING_APPROVAL": "⏳ Очікує схвалення",
    "READY": "✅ Готово",
    "PUBLISHING": "📤 Публікую…",
    "PUBLISHED": "✅ Опубліковано",
    "FAILED": "❌ Помилка",
    "PAUSED": "⏸️ Призупинено",
    "CANCELLED": "🚫 Скасовано",
}

SCENE_STATUS_TEXT = {
    "PENDING": "очікує",
    "RUNNING": "у роботі",
    "READY": "готова",
    "FAILED": "помилка",
    "PAUSED": "призупинена",
    "CANCELLED": "скасована",
}


def _key(status: str | Enum) -> str:
    return status.value if isinstance(status, Enum) else str(status)


def job_status_text(status: str | Enum) -> str:
    key = _key(status)
    return JOB_STATUS_TEXT.get(key, key)


def scene_status_text(status: str | Enum) -> str:
    key = _key(status)
    return SCENE_STATUS_TEXT.get(key, key)
