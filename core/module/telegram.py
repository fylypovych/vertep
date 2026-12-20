"""Install a configured legacy bot once and follow the operator's lifecycle decisions."""
import logging
import os
from pathlib import Path
from threading import RLock

logger = logging.getLogger(__name__)
_lock = RLock()


def enabled(*, migrate=False) -> bool:
    from core.workflow.runtime import module_runtime
    from core.first_run import config_root
    from .lifecycle import BUNDLED
    if "telegram" not in BUNDLED:
        return False
    with _lock:
        try:
            lifecycle = module_runtime().lifecycle
            record = lifecycle.refresh_telegram() if migrate else lifecycle.record("telegram")
            if migrate and not record:
                marker = Path(config_root()) / "telegram-module-migrated"
                if marker.exists():
                    return False
                from adapters.telegram import TelegramAdapter
                webhook = (os.getenv("TELEGRAM_WEBHOOK_ENABLED", "").lower() in {"1", "true", "yes"}
                           and os.getenv("TELEGRAM_WEBHOOK_SECRET"))
                if not webhook and not TelegramAdapter().configured() and os.getenv("VERTEP_CHARACTER_BOT_POLLING") != "1":
                    return False
                lifecycle.install_bundled("telegram")
                lifecycle.activate("telegram")
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch(mode=0o600)
                record = lifecycle.record("telegram")
            return bool(record and record["state"] == "ACTIVE"
                        and record["package"].get("bundled") == "telegram")
        except Exception:
            logger.exception("Telegram lifecycle is unavailable")
            return False
