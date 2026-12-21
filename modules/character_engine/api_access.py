"""CE1's request-bound link to the authenticated CORE Gateway."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit
from uuid import NAMESPACE_URL, uuid5

from .api_v1 import APIError, Grant, one

_PATH = "/api/modules/self/character-engine/ce1/authorize"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GatewayAccess:
    def __init__(self, *, core_url, token, store):
        base = urlsplit(core_url)
        if (base.scheme not in {"http", "https"} or not base.hostname or base.username is not None
                or base.password is not None or base.path not in {"", "/"} or base.query or base.fragment):
            raise ValueError("invalid configured CORE origin")
        self.base, self.token, self.store = core_url.rstrip("/"), token.decode("ascii"), store

    def __call__(self, *, method, route, actor, role, headers, request):
        action = request.action
        context = one(headers, "x-vertep-user-context")
        admin_only = {"delete_instance", "approve_profile", "propose_profile", "list_approvals"}
        allowed = {"create_instance", "export_instance", "configure_aging"} | admin_only
        if not context or len(context) > 4096 or action not in allowed:
            raise APIError(403, "forbidden")
        if action in admin_only and role != "admin":
            raise APIError(403, "forbidden")
        if action == "export_instance" and request.payload.get("include_private") is True:
            raise APIError(403, "private_export_forbidden")
        if action == "create_instance":
            character, timeline = request.payload.get("character_id"), request.payload.get("timeline_id")
            if (not isinstance(character, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", character)
                    or not isinstance(timeline, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", timeline)):
                raise APIError(422, "invalid_schema")
            brand, owner = "", actor
            instance = str(uuid5(NAMESPACE_URL, f"vertep:ce1:{character}/{timeline}"))
        else:
            instance = request.args["id"]
            if action == "export_instance":
                brand, character, timeline, owner = self.store.resolve_export_instance(instance, actor, role)
            else:
                brand, character, timeline, owner = self.store.resolve_management_instance(
                    instance, one(headers, "x-vertep-brands"),
                    delete_key=(actor, request.key) if action == "delete_instance" else None)
        query = urlencode({"method": method, "route": route, "character": character, "timeline": timeline, "brand": brand})
        query_request = urllib.request.Request(f"{self.base}{_PATH}?{query}",
                                             headers={"x-vertep-module-token": self.token,
                                                      "x-vertep-user-context": context})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(query_request, timeout=5) as response:
                raw = response.read(4097)
            if len(raw) > 4096:
                raise ValueError("oversized response")
            result = json.loads(raw)
        except urllib.error.HTTPError as error:
            status = 403 if error.code == 403 else 503
            raise APIError(status, "forbidden" if status == 403 else "dependency_unavailable") from None
        except (OSError, ValueError):
            raise APIError(503, "dependency_unavailable") from None
        if (type(result) is not dict or set(result) != {"actor", "role", "brand", "action"}
                or (result["actor"], result["role"], result["action"]) != (actor, role, action)
                or (brand and result["brand"] != brand)):
            raise APIError(403, "forbidden")
        return Grant(actor, result["brand"], character, timeline, instance, frozenset({action}),
                     export_owner=owner if action == "export_instance" else None,
                     management_owner=owner if action != "export_instance" and action != "create_instance" else None)
