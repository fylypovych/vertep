"""CE API v1 route and authorization boundary.

The installed module has only the separately scoped profile/knowledge grants.
Those grants do not authorize any operation here. A trusted, operation-specific
resolver can be bound only by the application, never by forwarded JSON/headers.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

JSON = "application/json; charset=utf-8"
_MAX_BODY = 24 * 1024 * 1024
_ID = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}"
_ROUTE_SPECS = {
    "/instances": {"GET": "list_instances", "POST": "create_instance"},
    "/instances/{id}": {"GET": "read_instance", "DELETE": "delete_instance"},
    "/instances/{id}/initialize": {"POST": "initialize"},
    "/instances/{id}/state": {"GET": "read_state"},
    "/instances/{id}/profile": {"GET": "read_profile", "PATCH": "update_profile"},
    "/instances/{id}/approvals": {"GET": "list_approvals", "POST": "propose_profile"},
    "/instances/{id}/approvals/{approval_id}": {"POST": "approve_profile"},
    "/instances/{id}/conversations": {"POST": "create_conversation"},
    "/instances/{id}/conversations/{cid}/messages": {"GET": "list_messages"},
    "/instances/{id}/conversations/{cid}/turns": {"POST": "create_turn"},
    "/operations/{id}": {"GET": "read_operation"},
    "/operations/{id}/cancel": {"POST": "cancel_operation"},
    "/instances/{id}/memories": {"GET": "list_memories"},
    "/instances/{id}/relationships": {"GET": "list_relationships"},
    "/instances/{id}/goals": {"GET": "list_goals"},
    "/instances/{id}/journal": {"GET": "list_journal"},
    "/instances/{id}/reflect": {"POST": "reflect"},
    "/instances/{id}/advance": {"POST": "advance"},
    "/instances/{id}/aging": {"POST": "configure_aging"},
    "/instances/{id}/export": {"POST": "export_instance"},
}
ROUTES = (*_ROUTE_SPECS, "/health")
_MATCHERS = tuple(
    (re.compile("".join(f"(?P<{p[1:-1]}>{_ID})" if p.startswith("{") else re.escape(p)
                         for p in re.split(r"(\{[a-z_]+\})", path))), methods)
    for path, methods in _ROUTE_SPECS.items()
)


class APIError(ValueError):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Grant:
    """A trusted application resolver's verified actor and exact resource scope."""
    actor_id: str
    brand_id: str
    character_id: str
    timeline_id: str
    instance_id: str
    operations: frozenset[str]
    private_export: bool = False
    export_owner: str | None = None  # Public package only; never replaces the actor.
    management_owner: str | None = None  # Exact instance owner for Gateway management, not caller identity.


@dataclass(frozen=True)
class Request:
    action: str
    args: dict
    query: dict
    payload: dict
    key: str | None
    if_match: int | None


def one(headers, name):
    values = headers.get_all(name, [])
    return values[0] if len(values) == 1 else None


def route_path(target):
    return target.split("?", 1)[0].split("#", 1)[0]


def handles(target):
    path = route_path(target)
    return path in {"/instances", "/operations"} or path.startswith(("/instances/", "/operations/"))


def error_response(status, code):
    return status, JSON, encode({"error": {
        "code": code, "message": code.replace("_", " "),
        "correlation_id": str(uuid4()), "retryable": status in {429, 503},
    }})


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), default=_wire).encode()


def _wire(value):
    from dataclasses import asdict, is_dataclass
    from datetime import date
    from decimal import Decimal
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("not a JSON value")


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def payload(reader, headers, method):
    if headers.get_all("transfer-encoding"):
        raise APIError(400, "invalid_body")
    lengths = headers.get_all("content-length", [])
    if not lengths:
        return {}
    if len(lengths) != 1 or re.fullmatch(r"[0-9]{1,9}", lengths[0]) is None:
        raise APIError(400, "invalid_body")
    count = int(lengths[0])
    if not count:
        return {}
    mtype = (one(headers, "content-type") or "").split(";", 1)[0].strip().lower()
    if count > _MAX_BODY or mtype != "application/json" or method == "GET":
        raise APIError(400, "invalid_body")
    try:
        raw = reader(count)
        if len(raw) != count:
            raise ValueError("incomplete body")
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if type(result) is not dict:
            raise ValueError("expected object")
        return result
    except (OSError, ValueError, RecursionError):
        raise APIError(422, "invalid_body") from None


def handle(method, target, headers, *, token, reader, api):
    import hmac
    supplied = one(headers, "x-vertep-module-token")
    if not token or supplied is None or not supplied.isascii() or not hmac.compare_digest(token, supplied.encode()):
        return error_response(401, "unauthenticated")
    try:
        url = urlsplit(target)
        if url.netloc or url.scheme or url.fragment:
            raise APIError(400, "invalid_path")
        selected = next(((match, methods) for pattern, methods in _MATCHERS
                         if (match := pattern.fullmatch(url.path)) is not None), None)
        if selected is None:
            raise APIError(404, "not_found")
        match, methods = selected
        if method not in methods:
            raise APIError(405, "method_not_allowed")
        actor = one(headers, "x-vertep-user")
        role = one(headers, "x-vertep-role")
        brands = one(headers, "x-vertep-brands")
        if (not actor or not actor.isprintable() or len(actor) > 160 or role not in {"admin", "moderator"}
                or not brands or len(brands) > 4096 or (brands == "*" and role != "admin")
                or headers.get_all("x-vertep-caller") or headers.get_all("x-vertep-caller-module")):
            raise APIError(403, "forbidden")
        if api is None:
            raise APIError(403, "operation_grant_unavailable")
        action = methods[method]
        args = match.groupdict()
        query = parse_qs(url.query, strict_parsing=True, max_num_fields=4) if url.query else {}
        if any(len(x) != 1 for x in query.values()):
            raise APIError(400, "invalid_query")
        data = payload(reader, headers, method)
        if len(headers.get_all("idempotency-key", [])) > 1:
            raise APIError(400, "invalid_idempotency_key")
        key = one(headers, "idempotency-key")
        if method != "GET":
            body_key = data.pop("idempotency_key", None)
            if (key is not None and body_key is not None and key != body_key):
                raise APIError(400, "invalid_idempotency_key")
            key = body_key if key is None else key
            if type(key) is not str or re.fullmatch(_ID, key) is None:
                raise APIError(400, "invalid_idempotency_key")
        if len(headers.get_all("if-match", [])) > 1:
            raise APIError(400, "invalid_revision")
        revision = one(headers, "if-match")
        if revision is not None:
            if re.fullmatch(r'"[0-9]{1,18}"', revision) is None:
                raise APIError(400, "invalid_revision")
            revision = int(revision[1:-1])
        request = Request(action, args, {k: v[0] for k, v in query.items()}, data, key, revision)
        # Raw forwarded headers are never interpreted as an operation grant.
        grant = (api.gateway_resolve(method=method, route=url.path, actor=actor, role=role,
                                     headers=headers, request=request) if api.gateway_resolve is not None
                 else api.resolve(actor, action, args))
        if (type(grant) is not Grant or grant.actor_id != actor or action not in grant.operations
                or (brands != "*" and grant.brand_id not in brands.split(","))
                or any(type(x) is not str or re.fullmatch(_ID, x) is None for x in
                       (grant.brand_id, grant.character_id, grant.timeline_id, grant.instance_id))
                or (url.path.startswith("/instances/") and args["id"] != grant.instance_id)):
            raise APIError(403, "forbidden")
        result = api.execute(grant, request)
        status, content = result
        if isinstance(content, bytes):
            return status, "application/zip", content
        return status, JSON, encode(content)
    except APIError as exc:
        return error_response(exc.status, exc.code)
    except (ValueError, RecursionError):
        return error_response(422, "invalid_request")
    except Exception:
        return error_response(503, "dependency_unavailable")


@dataclass(frozen=True)
class API:
    resolve: Callable
    execute: Callable
    gateway_resolve: Callable | None = None
