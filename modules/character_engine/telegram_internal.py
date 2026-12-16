"""Non-public CORE-to-Engine Telegram ingress, signed for exact bytes and path."""
import hashlib
import hmac
import re
import time

PATH = "/_internal/character-text/telegram-update"
SIGNATURE_HEADER = "x-vertep-character-bot-signature"
_CONTEXT = b"vertep-character-bot-update-v1\x00"
MAX_BODY = 24 * 1024


def verified(token: bytes, signature: str, body: bytes, *, now=None) -> bool:
    if (type(signature) is not str or not re.fullmatch(r"[0-9]{10}:[a-f0-9]{64}", signature)
            or not token or not 1 <= len(body) <= MAX_BODY):
        return False
    stamp, supplied = signature.split(":", 1)
    if abs(int(time.time() if now is None else now) - int(stamp)) > 15:
        return False
    expected = hmac.new(token, _CONTEXT + stamp.encode("ascii") + b"\x00" + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied, expected)
