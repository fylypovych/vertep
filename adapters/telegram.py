import os
import json
import time
import logging

import httpx

from core.logging_config import secret_redact as _redact

logger = logging.getLogger(__name__)


def _integration_secret(name: str) -> str | None:
    try:
        from core.first_run import ensure_secret_store
        return ensure_secret_store().get(name)
    except Exception:
        return None


def api_root() -> str:
    """Root URL of the Telegram Bot API.

    ``TELEGRAM_API_BASE`` points the adapter at a controlled Bot API
    transport (a disposable local endpoint used by the automated Telegram
    acceptance).  Without it the public Telegram API is used.
    """
    override = (os.getenv("TELEGRAM_API_BASE") or "").strip().rstrip("/")
    return override or "https://api.telegram.org"


def _fsync_directory(path) -> bool:
    """Flush directory metadata so a rename inside it survives power loss.

    ``fsync`` of the renamed file does not make the new directory entry
    durable.  Directory handles are a POSIX feature: on Windows ``os.open``
    on a directory fails with ``PermissionError`` and the platform exposes no
    equivalent for flushing directory metadata, so the guarantee is simply not
    available there.  Report the outcome instead of raising, otherwise offset
    persistence would break on every save on non-POSIX platforms.

    Returns ``True`` when the directory was flushed.
    """
    try:
        directory_fd = os.open(path, os.O_RDONLY)
    except OSError:
        # No directory handle support (Windows) or the directory vanished.
        return False
    try:
        os.fsync(directory_fd)
    except OSError:
        return False
    finally:
        os.close(directory_fd)
    return True


def _not_delivered() -> dict:
    """Nothing reached Telegram: callers and logs must not read this as a delivery."""
    logger.warning("Telegram message was not delivered: TELEGRAM_BOT_TOKEN is not configured")
    return {"status": "STUB", "delivered": False, "reason": "TELEGRAM_BOT_TOKEN is not configured"}


class TelegramAdapter:
    def __init__(self) -> None:
        self.token = _integration_secret("telegram_bot_token") or os.getenv("TELEGRAM_BOT_TOKEN") or ""
        self.api_root = api_root()
        self.base_url = f"{self.api_root}/bot{self.token}"

    def configured(self) -> bool:
        return bool(self.token)

    def send_message(self, chat_id: str, text: str, reply_markup: dict | None = None) -> dict:
        if not self.configured():
            return _not_delivered()
        text = _redact(text)
        last_error = None
        for attempt in range(int(os.getenv("TELEGRAM_RETRIES", "3"))):
            try:
                payload = {"chat_id": chat_id, "text": text}
                if reply_markup:
                    payload["reply_markup"] = reply_markup
                response = httpx.post(f"{self.base_url}/sendMessage", json=payload, timeout=20)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPError as error:
                last_error = error
                time.sleep(2 ** attempt)
        raise last_error or RuntimeError("Telegram send failed")

    def download_file(self, file_id: str, max_bytes: int = 25 * 1024 * 1024) -> tuple[bytes, str]:
        if not self.configured():
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
        metadata = httpx.get(f"{self.base_url}/getFile", params={"file_id": file_id}, timeout=20)
        metadata.raise_for_status()
        file_path = metadata.json().get("result", {}).get("file_path")
        if not file_path:
            raise RuntimeError("Telegram returned no file_path")
        response = httpx.get(f"{self.api_root}/file/bot{self.token}/{file_path}", timeout=60)
        response.raise_for_status()
        if len(response.content) > max_bytes:
            raise RuntimeError("Telegram attachment exceeds configured size limit")
        return response.content, os.path.basename(file_path)

    def set_webhook(self, public_url: str, secret_token: str = "") -> dict:
        if not self.configured():
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
        payload = {"url": public_url.rstrip("/") + "/api/telegram/webhook"}
        if secret_token:
            payload["secret_token"] = secret_token
        response = httpx.post(f"{self.base_url}/setWebhook", json=payload, timeout=20)
        response.raise_for_status()
        return response.json()

    def delete_webhook(self) -> dict:
        if not self.configured():
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
        response = httpx.post(f"{self.base_url}/deleteWebhook", timeout=20)
        response.raise_for_status()
        return response.json()

    def get_me(self) -> dict:
        if not self.configured():
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
        response = httpx.get(f"{self.base_url}/getMe", timeout=20)
        response.raise_for_status()
        return response.json()

    def get_updates(self, offset: int, timeout: int = 30, allowed_updates: str | None = None) -> dict:
        if not self.configured():
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
        params = {"timeout": timeout, "offset": offset}
        if allowed_updates:
            params["allowed_updates"] = allowed_updates
        response = httpx.get(f"{self.base_url}/getUpdates", params=params, timeout=timeout + 10)
        response.raise_for_status()
        return response.json()

    def answer_callback(self, callback_query_id: str, text: str) -> dict:
        if not self.configured():
            return _not_delivered()
        response = httpx.post(f"{self.base_url}/answerCallbackQuery",
                              json={"callback_query_id": callback_query_id, "text": text}, timeout=20)
        response.raise_for_status()
        return response.json()

    def send_video(self, chat_id: str, video_path: str, caption: str = "") -> dict:
        if not self.configured():
            return _not_delivered()
        with open(video_path, "rb") as video_file:
            response = httpx.post(f"{self.base_url}/sendVideo",
                                  data={"chat_id": chat_id, "caption": _redact(caption[:1024])},
                                  files={"video": video_file}, timeout=120)
        response.raise_for_status()
        return response.json()

    def send_photo(self, chat_id: str, photo_path: str, caption: str = "",
                   reply_markup: dict | None = None) -> dict:
        if not self.configured():
            return _not_delivered()
        data = {"chat_id": chat_id, "caption": _redact(caption[:1024])}
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)  # multipart fields must be strings
        with open(photo_path, "rb") as photo_file:
            response = httpx.post(f"{self.base_url}/sendPhoto",
                                  data=data,
                                  files={"photo": photo_file}, timeout=60)
        response.raise_for_status()
        return response.json()


def __getattr__(name):
    if name == "TelegramPollingService":
        from modules.telegram.polling import TelegramPollingService
        return TelegramPollingService
    raise AttributeError(name)
