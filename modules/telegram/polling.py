"""Single-consumer Telegram polling with a durable update offset."""
import json
import logging
import os
import pathlib
import threading
import time
from typing import Callable

import httpx

from core.first_run import config_root
from core.logging_config import secret_redact as _redact

logger = logging.getLogger(__name__)


class TelegramPollingService:
    def __init__(
        self,
        token: str,
        on_update: Callable[[dict], None],
        offset_file: pathlib.Path | None = None,
    ) -> None:
        self.token = token
        from adapters.telegram import api_root
        self.api_root = api_root()
        self.base_url = f"{self.api_root}/bot{self.token}"
        self.on_update = on_update
        self.offset_file = offset_file or (config_root() / "telegram_polling_state.json")
        self.last_error: str | None = None
        self.last_update_id: int | None = None
        self.last_message_at: str | None = None
        self.offset = self._load_offset()
        self._running = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._consecutive_failures = 0

    def _load_offset(self) -> int:
        try:
            if self.offset_file.exists():
                data = json.loads(self.offset_file.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("Telegram polling state must be a JSON object")
                self.last_update_id = data.get("last_update_id")
                self.last_message_at = data.get("last_message_at")
                return int(data.get("offset", 0))
        except (OSError, ValueError, TypeError):
            pass
        return 0

    def _save_offset(self) -> None:
        self._save_offset_data(self.offset)

    def _save_offset_data(self, offset: int) -> None:
        self.offset_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "offset": offset,
            "last_update_id": self.last_update_id,
            "last_message_at": self.last_message_at,
        }
        data = json.dumps(payload, ensure_ascii=False, indent=2)
        temporary = self.offset_file.parent / (self.offset_file.name + ".tmp")
        fh = temporary.open("w", encoding="utf-8")
        try:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        finally:
            fh.close()
        temporary.replace(self.offset_file)
        # ``fsync`` of the file alone does not make the directory entry created
        # by replace durable across a power loss.  Persist the rename as well.
        from adapters.telegram import _fsync_directory
        _fsync_directory(self.offset_file.parent)

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self.last_error = None
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
        if self._thread is not None:
            self._thread.join(timeout=15)
            self._thread = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def _interruptible_sleep(self, seconds: float) -> None:
        """Sleep that wakes up promptly when stop() is called."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            with self._lock:
                if not self._running:
                    return
            time.sleep(min(0.5, deadline - time.monotonic()))

    def _run(self) -> None:
        # Keep ownership until the last long poll has returned, including after stop().
        from contextlib import ExitStack
        with ExitStack() as stack:
            self.offset_file.parent.mkdir(parents=True, exist_ok=True)
            lease = stack.enter_context(self.offset_file.with_suffix(".lock").open("a+b"))
            while self.running:
                try:
                    if os.name == "nt":
                        import msvcrt
                        lease.seek(0)
                        msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except (BlockingIOError, PermissionError):
                    self._interruptible_sleep(0.5)
                    continue
                self.offset = max(self.offset, self._load_offset())
                self._poll()
                return

    def _poll(self) -> None:
        try:
            self._delete_webhook()
        except Exception as error:
            logger.warning("Telegram deleteWebhook failed: %s", str(error).replace(self.token, "***"))

        while True:
            with self._lock:
                if not self._running:
                    break
            try:
                updates = self._get_updates()
                if not updates:
                    continue
                self._consecutive_failures = 0
                self.last_error = None
                new_offset = self.offset
                for update in updates:
                    with self._lock:
                        if not self._running:
                            break
                    try:
                        self.on_update(update)
                    except httpx.HTTPStatusError as error:
                        status = error.response.status_code
                        if status == 429 or status >= 500:
                            raise
                        # A permanent refusal (e.g. an expired callback query) never succeeds on retry.
                        self.last_error = f"Telegram update skipped after HTTP {status}"  # str(error) carries the token URL
                        logger.warning(self.last_error)
                    except (httpx.HTTPError, OSError, RuntimeError):
                        raise  # transient: keep the offset so the update is retried
                    except Exception as error:
                        # A defect in one update must not block every later one.
                        self.last_error = _redact(str(error).replace(self.token, "***"))
                        logger.exception("Telegram update skipped: %s", self.last_error)
                    update_id = update.get("update_id")
                    if update_id is not None:
                        new_offset = update_id + 1
                        self.last_update_id = update_id
                self._save_offset_data(new_offset)
                self.offset = new_offset
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 429:
                    retry_after = 5
                    try:
                        retry_after = int(error.response.json().get("parameters", {}).get("retry_after", 5))
                    except Exception:
                        pass
                    logger.warning("Telegram rate limited (429), sleeping %ds", retry_after)
                    self.last_error = f"429 rate limited, retry_after={retry_after}s"
                    self._interruptible_sleep(retry_after)
                    continue
                self.last_error = _redact(str(error).replace(self.token, "***"))
                logger.error("Telegram polling HTTP error: %s", self.last_error)
            except (httpx.HTTPError, OSError, RuntimeError) as error:
                self.last_error = _redact(str(error).replace(self.token, "***"))
                logger.error("Telegram polling transport error: %s", self.last_error)
            except Exception as error:
                self.last_error = _redact(str(error).replace(self.token, "***"))
                logger.exception("Telegram polling unexpected error: %s", self.last_error)
            with self._lock:
                if not self._running:
                    break
            delay = min(
                int(os.getenv("TELEGRAM_POLLING_RETRY_DELAY", "5")) * (2 ** self._consecutive_failures),
                int(os.getenv("TELEGRAM_POLLING_MAX_RETRY_DELAY", "300")),
            )
            self._consecutive_failures = min(self._consecutive_failures + 1, 10)
            logger.warning("Telegram polling retrying in %ds (attempt %d)", delay, self._consecutive_failures)
            self._interruptible_sleep(delay)

        logger.info("Telegram polling stopped")

    def _delete_webhook(self) -> None:
        response = httpx.post(f"{self.base_url}/deleteWebhook", timeout=20)
        response.raise_for_status()

    def _get_updates(self) -> list[dict]:
        timeout = int(os.getenv("TELEGRAM_POLLING_TIMEOUT", "30"))
        params: dict[str, object] = {"timeout": timeout, "offset": self.offset}
        allowed_updates = os.getenv("TELEGRAM_POLLING_ALLOWED_UPDATES", "")
        if allowed_updates:
            params["allowed_updates"] = [item.strip() for item in allowed_updates.split(",") if item.strip()]
        response = httpx.get(f"{self.base_url}/getUpdates", params=params, timeout=timeout + 10)
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError(f"Telegram API error: {result.get('description')}")
        updates = result.get("result", [])
        if updates:
            self.last_error = None
        return updates
