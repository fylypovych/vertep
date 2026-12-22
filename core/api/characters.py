"""All Character operations carry the authenticated user context to Characters."""

from __future__ import annotations

import base64
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from ..brand_store import BrandStoreError, require_known_brands
from ..module.gateway import call_module, issue_user_context
from ..module.navigation import require_module
from ..configuration import SAFE_ID

CharacterId = Annotated[str, Path(pattern=SAFE_ID.pattern)]

router = APIRouter()

_MODULE = "characters"
_NOT_READY = "Characters module is not installed or not READY"


def _call(
    request: Request,
    method: str,
    route: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    extra_headers: dict[str, str] | None = None,
    raw: bool = False,
) -> Any:
    """Forward one request to the Characters module through the Gateway.

    ``call_module`` returns ``None`` when no module instance is READY and
    raises for undeclared routes. Module errors retain their HTTP status.
    """
    identity = getattr(request.state, "vertep_identity", None)
    if identity is None:
        raise HTTPException(401, "Authentication required")
    actor, role = identity
    brands = getattr(request.state, "vertep_brands", set())
    headers = {
        **(extra_headers or {}),
        "x-vertep-caller": "user",
        "x-vertep-user": actor,
        "x-vertep-role": role,
        "x-vertep-user-context": issue_user_context(actor, role, _MODULE),
        "x-vertep-brands": "*" if brands is None else ",".join(sorted(brands)),
    }
    try:
        answer = call_module(
            _MODULE,
            method,
            route,
            params=params,
            json_body=json_body,
            extra_headers=headers,
            **({"raw": True} if raw else {}),
        )
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(503, f"Characters module unavailable: {error}") from error
    if answer is None:
        raise HTTPException(503, _NOT_READY)
    status, body = answer
    if status >= 400:
        detail = body.get("error") if isinstance(body, dict) else None
        raise HTTPException(status, detail or f"Characters module error ({status})")
    return body


def _segment(value: str) -> str:
    return quote(str(value), safe="")


def _brand_params(brand_id: str | None) -> dict[str, Any] | None:
    """Query params for reads; the brand is forwarded only when named."""
    return {"brand_id": brand_id} if brand_id else None


@router.get("/api/characters", dependencies=[require_module("characters")])
def list_characters(request: Request, brand_id: str | None = Query(None)):
    """List characters visible to the acting brand (owner + active)."""
    return _call(request, "GET", "/characters", params=_brand_params(brand_id))


@router.get("/api/characters/{character_id}", dependencies=[require_module("characters")])
def get_character(request: Request, character_id: CharacterId, brand_id: str | None = Query(None)):
    """Get a single character with its full profile."""
    return _call(
        request,
        "GET",
        f"/characters/{_segment(character_id)}",
        params=_brand_params(brand_id),
    )


@router.post("/api/characters", status_code=201, dependencies=[require_module("characters")])
async def create_character(request: Request, response: Response, brand_id: str | None = Query(None)):
    """Create a character owned by ``brand_id``; the module is the writer."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(422, "Request body must be a JSON object")
    supplied_id = body.get("id")
    if supplied_id is not None and (not isinstance(supplied_id, str) or not SAFE_ID.fullmatch(supplied_id)):
        raise HTTPException(422, "Invalid character ID")
    if brand_id is None:
        response.status_code = 200
    if not body.get("name"):
        raise HTTPException(422, "name is required")
    try:
        await run_in_threadpool(require_known_brands, [brand_id])
    except BrandStoreError as error:
        raise HTTPException(error.status, error.detail) from error
    return await run_in_threadpool(
        _call, request, "POST", "/characters", params=_brand_params(brand_id), json_body=body,
    )


@router.put("/api/characters/{character_id}", dependencies=[require_module("characters")])
async def update_character(
    character_id: CharacterId, request: Request, brand_id: str | None = Query(None)
):
    """Update a character (owner only; administrator acts for any brand)."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(422, "Request body must be a JSON object")
    if body.get("id", character_id) != character_id:
        raise HTTPException(400, "Character ID cannot be changed")
    return await run_in_threadpool(
        _call,
        request,
        "PUT",
        f"/characters/{_segment(character_id)}",
        params=_brand_params(brand_id),
        json_body=body,
    )


@router.delete("/api/characters/{character_id}", dependencies=[require_module("characters")])
def delete_character(request: Request, character_id: CharacterId, brand_id: str | None = Query(None)):
    """Delete a character (owner only, no remaining references)."""
    from .resources import _character_dependencies
    dependencies = _character_dependencies(character_id)
    if dependencies["jobs"] or dependencies["brands"]:
        import json
        raise HTTPException(409, "Character is referenced by other resources",
                            headers={"X-Dependencies": json.dumps(dependencies)})
    return _call(
        request,
        "DELETE",
        f"/characters/{_segment(character_id)}",
        params=_brand_params(brand_id),
    )


@router.post("/api/characters/{character_id}/activate")
def activate_character(request: Request, character_id: CharacterId, brand_id: str = Query(...)):
    """Activate a character for collaboration (complete profile required)."""
    return _call(
        request,
        "POST",
        f"/characters/{_segment(character_id)}/activate",
        params=_brand_params(brand_id),
    )


@router.post("/api/characters/{character_id}/deactivate")
def deactivate_character(request: Request, character_id: CharacterId, brand_id: str = Query(...)):
    """Deactivate a character; existing material is preserved."""
    return _call(
        request,
        "POST",
        f"/characters/{_segment(character_id)}/deactivate",
        params=_brand_params(brand_id),
    )


@router.get("/api/characters/{character_id}/references", dependencies=[require_module("characters")])
def list_references(request: Request, character_id: CharacterId, brand_id: str | None = Query(None)):
    """List reference images of a character the acting brand may read."""
    return _call(
        request,
        "GET",
        f"/characters/{_segment(character_id)}/references",
        params=_brand_params(brand_id),
    )


@router.post("/api/characters/{character_id}/references", status_code=201, dependencies=[require_module("characters")])
async def upload_reference(
    character_id: CharacterId, request: Request, response: Response, brand_id: str | None = Query(None)
):
    """Upload a reference image.

    The panel sends the image file itself (not a JSON envelope); the module
    also accepts ``{"data_base64": ...}``. The raw form is re-encoded as
    JSON so the Gateway forwards one uniform content type.
    """
    if brand_id is None:
        response.status_code = 200
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(422, "Request body must be a JSON object")
        if not isinstance(body, dict):
            raise HTTPException(422, "Request body must be a JSON object")
        payload: Any = body
    else:
        raw = await request.body()
        if not raw:
            raise HTTPException(422, "image file required")
        payload = {"data_base64": base64.b64encode(raw).decode("ascii")}
    return await run_in_threadpool(
        _call,
        request,
        "POST",
        f"/characters/{_segment(character_id)}/references",
        params=_brand_params(brand_id),
        json_body=payload,
        extra_headers={"content-type": "application/json"},
    )


@router.delete("/api/characters/{character_id}/references/{filename}", dependencies=[require_module("characters")])
def delete_reference(request: Request, character_id: CharacterId, filename: str, brand_id: str | None = Query(None)):
    """Delete one reference image (owner only)."""
    return _call(
        request,
        "DELETE",
        f"/characters/{_segment(character_id)}/references/{_segment(filename)}",
        params=_brand_params(brand_id),
    )


@router.get("/api/characters/{character_id}/can-generate")
def check_generation_allowed(request: Request, character_id: CharacterId, brand_id: str | None = Query(None)):
    """Whether a NEW generation for ``brand_id`` may use the character."""
    return _call(
        request,
        "GET",
        f"/characters/{_segment(character_id)}/can-generate",
        params=_brand_params(brand_id),
    )


# D3/D4: the module declares the whole /knowledge section in its manifest
# (modules/characters/manifest.yaml). CORE exposes the two entry points the
# generation pipeline and the panel use; both forward through the Gateway,
# so the module remains the only writer and brand scope is re-derived there.
@router.post("/api/characters/{character_id}/knowledge")
async def character_knowledge_context(
    character_id: CharacterId, request: Request, brand_id: str = Query(...)
):
    """Query character knowledge context (and pin a job snapshot in job mode).

    Forwards to the module's declared ``POST /characters/{id}/context``
    route, which returns approved items under the acting brand's scope.
    """
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(422, "Request body must be a JSON object")
    return await run_in_threadpool(
        _call,
        request,
        "POST",
        f"/characters/{_segment(character_id)}/context",
        params=_brand_params(brand_id),
        json_body=body,
    )


@router.get("/api/characters/{character_id}/knowledge/sources")
def list_character_knowledge_sources(
    request: Request, character_id: CharacterId, brand_id: str | None = Query(None)
):
    """List knowledge sources of a character visible to the acting brand."""
    return _call(
        request,
        "GET",
        f"/characters/{_segment(character_id)}/knowledge/sources",
        params=_brand_params(brand_id),
    )
