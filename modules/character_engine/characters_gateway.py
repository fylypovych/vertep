"""Consume only CORE's request-bound profile grant; knowledge access remains disabled."""
from __future__ import annotations

import json
import re
import urllib.request
from urllib.parse import urlsplit
from typing import NoReturn

ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
GRANT_HEADER = "x-vertep-character-read-grant"
PROFILE_ROUTE = re.compile(rf"/characters/({ID})/({ID})/profile")
_FIELDS = {"id", "brand_id", "name", "active", "enabled"}


class CharactersUnavailable(RuntimeError):
    """No usable authorized profile; diagnostics never carry credentials."""
    code = "characters_scope_unavailable"

    def __init__(self) -> None:
        super().__init__(self.code)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class CharactersGateway:
    def __init__(self, *, core_url: str | None = None, token: bytes | None = None):
        self.core_url = core_url
        self.token = token

    def read_context(self, *, character_id: str, brand_id: str) -> NoReturn:
        """A narrow identity grant does not authorize knowledge or model input."""
        raise CharactersUnavailable()

    def read_profile(self, *, character_id: str, brand_id: str, grant: str) -> dict:
        if (not self.core_url or not self.token or not re.fullmatch(ID, brand_id)
                or not re.fullmatch(ID, character_id)
                or type(grant) is not str or not re.fullmatch(r"[A-Za-z0-9_=-]{1,2048}", grant)):
            raise CharactersUnavailable()
        try:
            origin = urlsplit(self.core_url)
            if (origin.scheme not in {"https", "http"} or not origin.hostname
                    or origin.username is not None or origin.password is not None
                    or origin.path not in {"", "/"} or origin.query or origin.fragment):
                raise ValueError("invalid configured CORE origin")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
            endpoint = f"/api/modules/self/character-engine/characters/{brand_id}/{character_id}/profile"
            request = urllib.request.Request(self.core_url.rstrip("/") + endpoint, method="GET",
                                             headers={GRANT_HEADER: grant,
                                                      "x-vertep-module-token": self.token.decode("ascii")})
            with opener.open(request, timeout=4) as response:
                raw = response.read(8193)
            if len(raw) > 8192:
                raise ValueError("invalid profile size")
            data = json.loads(raw)
            if (type(data) is not dict or set(data) != _FIELDS or data["brand_id"] != brand_id
                    or data["id"] != character_id or type(data["name"]) is not str
                    or not 1 <= len(data["name"]) <= 256 or not data["name"].isprintable()
                    or type(data["enabled"]) is not bool or type(data["active"]) is not bool):
                raise ValueError("invalid scoped profile response")
            return data
        except (OSError, ValueError):
            raise CharactersUnavailable() from None
