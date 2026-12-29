"""Upload of a character knowledge file and its Worker-side extraction (#506 K2)."""

from __future__ import annotations

import base64
import binascii
import logging
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field

from .. import knowledge_dispatch, pdf_knowledge
from ..module.navigation import require_module
from ..request_limit import max_file_bytes, max_knowledge_bytes
from .characters import _call, _segment

router = APIRouter()
logger = logging.getLogger(__name__)

VERIFIED_RIGHTS = {"owned", "licensed", "public_domain"}


class KnowledgeUpload(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    filename: str = Field(min_length=1, max_length=255)
    source_type: Literal["text", "markdown", "docx", "html"]
    data_base64: str = Field(min_length=1)
    rights_status: Literal["owned", "licensed", "public_domain", "unverified"]
    canon: bool = False  # fragments become canon drafts instead of reference knowledge


def _check_access(request: Request, brand_id: str) -> None:
    identity = getattr(request.state, "vertep_identity", None)
    if identity is None:
        raise HTTPException(401, "Authentication required")
    brands = getattr(request.state, "vertep_brands", set())
    if brands is not None and brand_id not in brands:  # None = administrator, every brand
        raise HTTPException(403, "Brand is not available to this user")


def _decoded_size(data_base64: str) -> int:
    try:
        return len(base64.b64decode(data_base64, validate=True))
    except (binascii.Error, ValueError) as error:
        raise HTTPException(422, "data_base64 is not valid base64") from error


def _queue(character_id: str, brand_id: str, source: dict, body: KnowledgeUpload) -> str:
    meta = {"character_id": character_id, "brand_id": brand_id, "source_id": source.get("source_id")}
    try:
        knowledge_dispatch.enqueue(meta, data_base64=body.data_base64, source_type=body.source_type)
    except knowledge_dispatch.ExtractionNotQueued as error:
        logger.warning("Knowledge extraction not queued: source_id=%s reason=%s", meta["source_id"], error)
        return "not_queued"
    return "queued"


@router.post("/api/characters/{character_id}/knowledge/upload", status_code=202,
             dependencies=[require_module("characters")])
def upload_character_knowledge(request: Request, character_id: str, body: KnowledgeUpload,
                               brand_id: str = Query(..., min_length=1)):
    """Register the file in Characters; verified rights start extraction on a Worker."""
    _check_access(request, brand_id)
    limit = max_knowledge_bytes()
    if len(body.data_base64) > limit * 4 // 3 + 8 or not 0 < _decoded_size(body.data_base64) <= limit:
        raise HTTPException(413, "File is empty or larger than the allowed size")
    source = _call(request, "POST", f"/characters/{_segment(character_id)}/knowledge/sources",
                   params={"brand_id": brand_id},
                   json_body={"title": body.title, "source_type": body.source_type,
                              "data_base64": body.data_base64, "rights_status": body.rights_status,
                              "origin": body.filename, **({"metadata": {"canon": True}} if body.canon else {})})
    # The module is the authority: an idempotent re-upload keeps the stored rights.
    rights = source.get("rights_status") if isinstance(source, dict) else None
    if rights not in VERIFIED_RIGHTS:
        return {"source": source, "extraction": "skipped_unverified_rights"}
    return {"source": source, "extraction": _queue(character_id, brand_id, source, body)}


@router.post("/api/characters/{character_id}/knowledge/upload-pdf", status_code=202,
             dependencies=[require_module("characters")])
def upload_character_pdf(request: Request, character_id: str, brand_id: str = Query(..., min_length=1),
                         file: UploadFile = File(...), title: str = Form(min_length=1, max_length=200),
                         rights_status: Literal["owned", "licensed", "public_domain", "unverified"] = Form(...),
                         canon: bool = Form(False)):
    """Read a PDF on a Worker into a Markdown source; the PDF is removed afterwards."""
    _check_access(request, brand_id)
    profile = _call(request, "GET", f"/characters/{_segment(character_id)}")
    if not isinstance(profile, dict) or profile.get("owner_brand_id") != brand_id:
        raise HTTPException(403, "Brand is not available to this user")
    if b"%PDF-" not in file.file.read(1024):
        raise HTTPException(422, "File is not a PDF")
    file.file.seek(0)
    try:
        saved = pdf_knowledge.store(file.file, max_file_bytes())
    except OverflowError:
        raise HTTPException(413, "File is empty or larger than the allowed size") from None
    except OSError:
        logger.exception("Uploaded PDF was not stored")
        raise HTTPException(507, "File could not be stored") from None
    try:
        task_id = knowledge_dispatch.enqueue_pdf(character_id, brand_id, {
            "name": saved["name"], "sha256": saved["sha256"], "title": title, "canon": canon,
            "filename": (file.filename or "book.pdf")[-255:], "rights_status": rights_status,
            "actor": request.state.vertep_identity[0]})
    except BaseException as error:
        pdf_knowledge.discard(saved["name"])
        if isinstance(error, knowledge_dispatch.ExtractionNotQueued):
            raise HTTPException(409, "No Worker is available to read the PDF") from error
        raise
    pdf_knowledge.forget_failures(character_id, brand_id)
    return {"task_id": task_id}


@router.get("/api/characters/{character_id}/knowledge/conversions", dependencies=[require_module("characters")])
def list_pdf_conversions(request: Request, character_id: str, brand_id: str = Query(..., min_length=1)):
    """PDF books being read now and those that failed; a finished book is an ordinary source."""
    _check_access(request, brand_id)
    return pdf_knowledge.conversions(character_id, brand_id)
