import logging
import time
from pathlib import Path

import httpx

from .models import Job, StoryboardVersion

logger = logging.getLogger(__name__)


def render_script(script: dict, job_id: str, limit: int = 3900) -> list[str]:
    """Format a script dict into Telegram-friendly text chunks."""
    title = script.get("title", "")
    description = script.get("description", "")
    hashtags = script.get("hashtags", [])
    scenes = script.get("scenes", [])
    blocks = [f"📝 Сценарій {job_id}\n{title}\n{description}".strip()]
    if hashtags:
        blocks.append("Хештеги: " + " ".join(f"#{h}" for h in hashtags))
    for i, scene in enumerate(scenes, 1):
        blocks.append(
            f"Сцена {i} · {scene.get('duration', 5)}с\n"
            f"Кадр: {scene.get('prompt', '—')}\n"
            f"Рух: {scene.get('video_prompt', '—')}\n"
            f"Текст: {scene.get('voiceover', '—')}"
        )
    chunks: list[str] = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(block) > limit:
            chunks.append(block[:limit])
            block = block[limit:]
        current = block
    if current:
        chunks.append(current)
    return chunks


def script_keyboard(job_id: str) -> dict:
    """Inline keyboard for script approval."""
    return {"inline_keyboard": [
        [
            {"text": "✅ Схвалити сценарій", "callback_data": f"sc_ok:{job_id}"},
            {"text": "🔄 Перегенерувати", "callback_data": f"sc_regen:{job_id}"},
        ],
        [
            {"text": "✍️ Запросити правки", "callback_data": f"sc_edit:{job_id}"},
            {"text": "❌ Відхилити", "callback_data": f"sc_reject:{job_id}"},
        ],
    ]}


def video_approval_keyboard(job_id: str, version: int | None = None) -> dict:
    """Inline keyboard for video approval, bound to the current version.

    Embedding the version in the ``vid_ok`` callback lets the handler reject a
    stale approval if the video was regenerated since the preview was sent.
    """
    ref = f"{job_id}:{version}" if version else job_id
    return {"inline_keyboard": [
        [
            {"text": "✅ Схвалити відео", "callback_data": f"vid_ok:{ref}"},
            {"text": "🔄 Перегенерувати", "callback_data": f"vid_regen:{job_id}"},
        ],
        [
            {"text": "✍️ Запросити правки", "callback_data": f"vid_edit:{job_id}"},
            {"text": "❌ Відхилити", "callback_data": f"vid_reject:{ref}"},
        ],
    ]}


def send_video_for_approval(chat_id: str, job: Job) -> bool:
    """Return whether Telegram accepted the MP4; keep the reason in CORE logs."""
    from adapters.telegram import TelegramAdapter
    adapter = TelegramAdapter()
    try:
        if not adapter.configured():
            reason = "adapter_not_configured"
        elif not job.output_path or not Path(job.output_path).is_file():
            reason = "mp4_unavailable"
        else:
            caption = f"🎥 Відео {job.job_id} готове."
            result = adapter.send_video(str(chat_id), str(job.output_path), caption=caption[:1024])
            if isinstance(result, dict) and result.get("ok") is True:
                return True
            reason = "telegram_did_not_accept_mp4"
    except Exception as error:
        # httpx exceptions can include the bot-token URL; never log raw exceptions.
        reason = type(error).__name__
    logger.warning("Telegram video delivery failed: %s", reason, extra={"job_id": job.job_id})
    return False


def _scene_text(scene) -> str:
    return (f"Сцена {scene.index} · {scene.duration:g} с\n"
            f"Текст: {scene.voiceover or '—'}\n"
            f"Кадр: {scene.prompt}\n"
            f"Рух: {scene.video_prompt}")


def render_storyboard(job: Job, storyboard: StoryboardVersion, limit: int = 3900,
                      shown_with_photo: set[int] | frozenset[int] = frozenset()) -> list[str]:
    """Header plus every scene not already sent as a photo with its own caption."""
    header = (f"🎬 Розкадровка {job.job_id}, версія {storyboard.version} · превʼю v{storyboard.image_version} ({storyboard.image_status})\n"
              f"{storyboard.title}\n{storyboard.description}".strip())
    blocks = [header]
    for scene in storyboard.scenes:
        if scene.index in shown_with_photo:
            continue
        status = "" if scene.image_artifact_id else "\nПревʼю: генерується"
        blocks.append(_scene_text(scene) + status)
    chunks: list[str] = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(block) > limit:
            chunks.append(block[:limit])
            block = block[limit:]
        current = block
    if current:
        chunks.append(current)
    return chunks


def send_storyboard_images(chat_id: str, job: Job, storyboard: StoryboardVersion, store_root: Path) -> set[int]:
    """Send each scene preview with the scene text as its caption; return the scenes sent."""
    from adapters.telegram import TelegramAdapter
    adapter = TelegramAdapter()
    sent: set[int] = set()
    if not adapter.configured():
        return sent
    for scene in storyboard.scenes:
        if not scene.image_artifact_id:
            continue
        # Issue #36: resolve the ACTUAL artifact file registered for this scene instead
        # of rebuilding the path from the current image-version folder. After a partial
        # revision unchanged scenes still reference their older artifact; looking them
        # up only inside the newest image-version directory would silently skip them.
        photo_path = next((store_root / job.job_id / artifact.path
                           for artifact in job.artifacts
                           if artifact.artifact_id == scene.image_artifact_id
                           and artifact.kind == "storyboard_image"
                           and (store_root / job.job_id / artifact.path).is_file()), None)
        if not photo_path:
            continue
        caption = _scene_text(scene)
        markup = image_storyboard_keyboard(job.job_id, storyboard.version, scene.index,
                                           storyboard.image_version)
        for attempt in (1, 2):
            try:
                adapter.send_photo(str(chat_id), str(photo_path), caption=caption[:1024], reply_markup=markup)
                sent.add(scene.index)
                break
            except httpx.TransportError as error:  # e.g. a short network outage: retry once
                failure = type(error).__name__
                if attempt == 2:
                    logger.warning("Storyboard photo for %s scene %s not sent: %s", job.job_id, scene.index, failure)
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                if status == 429 and attempt == 1:  # Telegram flood limit: wait as told, then retry once
                    try:
                        wait = float(error.response.json().get("parameters", {}).get("retry_after", 1))
                    except ValueError:
                        wait = 1.0
                    time.sleep(min(wait, 30))
                    continue
                logger.warning("Storyboard photo for %s scene %s not sent: HTTP %s", job.job_id, scene.index, status)
                break
            except Exception as error:  # noqa: BLE001 - the text and buttons are still sent
                # The type and HTTP status only: the error text carries the bot token URL.
                status = getattr(getattr(error, "response", None), "status_code", "")
                logger.warning("Storyboard photo for %s scene %s not sent: %s %s",
                               job.job_id, scene.index, type(error).__name__, status)
                break
    return sent


def storyboard_keyboard(job_id: str, version: int, image_version: int | None = None) -> dict:
    # Keep legacy callbacks; add image storyboard controls carrying the reviewed
    # image_version so stale image callbacks are rejected server-side (Issue #36).
    # Two buttons per row: wider rows cut the labels on a phone.
    reviewed = _imgv(image_version)
    return {"inline_keyboard": [
        [{"text": "✅ Схвалити", "callback_data": f"sb_ok:{job_id}:{version}"},
         {"text": "🔄 Перегенерувати", "callback_data": f"sb_regen:{job_id}:{version}"}],
        [{"text": "✍️ Запросити правки", "callback_data": f"sb_edit:{job_id}:{version}"},
         {"text": "❌ Відхилити", "callback_data": f"sb_reject:{job_id}:{version}"}],
        [{"text": "🖼️ Схвалити превʼю", "callback_data": f"sb_img_ok:{job_id}:{version}:{reviewed}"},
         {"text": "🔁 Нові превʼю", "callback_data": f"sb_img_regen:{job_id}:{version}:{reviewed}"}],
        [{"text": "✏️ Правки превʼю", "callback_data": f"sb_img_edit:{job_id}:{version}:{reviewed}"}],
    ]}


def _imgv(image_version: int | None) -> str:
    return str(image_version) if image_version else ""


def image_storyboard_keyboard(job_id: str, version: int, scene_index: int | None = None,
                              image_version: int | None = None) -> dict:
    if scene_index is not None:
        return {"inline_keyboard": [[
            {"text": f"🔁 Сцена {scene_index}", "callback_data": f"sb_img_scene:{job_id}:{version}:{_imgv(image_version)}:{scene_index}"},
            {"text": "🖼️ Схвалити превʼю", "callback_data": f"sb_img_ok:{job_id}:{version}:{_imgv(image_version)}"},
        ]]}
    return storyboard_keyboard(job_id, version, image_version)
