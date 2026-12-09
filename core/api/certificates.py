"""System API certificate routes (Issue #110 Phase E).

Extracted verbatim from ``core/app.py``: the same paths, methods and response
codes.  The actual logic calls the Certificate Manager via :func:`_internal_api`.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request

from ..api._internal import _internal_api

router = APIRouter()


@router.get("/api/system/certificates")
async def system_certificates():
    return await _internal_api("GET", "CERTIFICATE_MANAGER_URL", "/certificate")


from core.local_node import sync_local_core_server_certificate


@router.post("/api/system/certificates/renew")
async def renew_system_certificate(request: Request):
    # The address the administrator actually uses must be in the certificate.
    host = quote(request.url.hostname or "", safe="")
    result = await _internal_api("POST", "CERTIFICATE_MANAGER_URL", f"/certificate/renew?host={host}")
    sync_local_core_server_certificate()
    return result
