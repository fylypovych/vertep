"""Bind one tokenless Telegram process to one leased polling transport."""
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

import httpx
from fastapi import HTTPException

from modules.telegram.polling import TelegramPollingService

logger = logging.getLogger(__name__)


class PollingGateway(TelegramPollingService):
    """The module can only process the next update actually received from Telegram."""

    process = None

    def stop(self):
        with self._lock:
            self._running = False
        process = self.process
        if process and process.poll() is None:
            process.terminate()
        super().stop()

    def _poll(self):
        entry = Path(__file__).resolve().parents[2] / "modules" / "telegram" / "bot.py"
        env = {key: os.environ[key] for key in ("TELEGRAM_POLLING_RETRY_DELAY",
                                                "TELEGRAM_POLLING_MAX_RETRY_DELAY") if key in os.environ}
        while self.running:
            try:
                with subprocess.Popen([sys.executable, "-I", "-S", str(entry)], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, text=True, env=env) as process:
                    self.process = process
                    try:
                        self._serve(process)
                    finally:
                        if process.poll() is None:
                            process.terminate()
                        self.process = None
            except (OSError, ValueError):
                if self.running:
                    logger.warning("Telegram module transport interrupted")
            if self.running:
                self._interruptible_sleep(2)

    def _serve(self, process):
        batch = []
        cursor = 0
        opened = False
        for line in process.stdout:
            if not self.running:
                return
            packet = json.loads(line)
            if not isinstance(packet, dict):
                raise PermissionError
            route = packet.get("route")
            result = None
            try:
                if packet == {"route": "/updates/open"} and not opened:
                    opened = True
                    try:
                        self._delete_webhook()
                    except httpx.HTTPError:
                        logger.warning("Telegram webhook removal failed")
                elif opened and packet == {"route": "/updates/next"} and not batch:
                    batch = self._get_updates()
                    if not self.running:
                        return
                    result = [item["update_id"] for item in batch]
                elif (route == "/updates/dispatch" and cursor < len(batch)
                      and packet == {"route": route, "update_id": batch[cursor]["update_id"]}):
                    try:
                        self.on_update(batch[cursor])
                    except HTTPException as error:
                        if error.status_code >= 500 or error.status_code == 429:
                            raise RuntimeError("Telegram route unavailable") from error
                    except httpx.HTTPStatusError as error:
                        if error.response.status_code == 429 or error.response.status_code >= 500:
                            raise
                        logger.warning("Telegram update refused with HTTP %s", error.response.status_code)
                    except (httpx.HTTPError, OSError, RuntimeError):
                        raise
                    except Exception:
                        logger.warning("Telegram update could not be processed")
                    cursor += 1
                elif packet == {"route": "/updates/commit"} and batch and cursor == len(batch):
                    self.last_update_id = batch[-1]["update_id"]
                    self.last_message_at = datetime.now(timezone.utc).isoformat()
                    self._save_offset_data(self.last_update_id + 1)
                    self.offset = self.last_update_id + 1
                    batch, cursor = [], 0
                else:
                    raise PermissionError("Telegram polling route denied")
                response = {"result": result}
            except PermissionError:
                raise
            except (httpx.HTTPError, OSError, RuntimeError) as error:
                batch, cursor = [], 0
                retry = 0
                if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 429:
                    try:
                        retry = int(error.response.json().get("parameters", {}).get("retry_after", 5))
                    except (TypeError, ValueError, AttributeError):
                        retry = 5
                response = {"retry": retry}
                logger.warning("Telegram polling request will be retried")
            if not self.running:
                return
            process.stdin.write(json.dumps(response) + "\n")
            process.stdin.flush()
