"""A PDF book becomes a Markdown knowledge source; the PDF itself is not kept (owner decision 29.12).

The PDF waits in ``tmp_work/tmp`` while a Text Worker reads it through
``/api/tasks/{task_id}/inputs/{name}``. CORE registers the returned Markdown in
Characters, hands over its fragments and removes the PDF, also after a failure:
the person still has the original and sees why it failed.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import time
from typing import BinaryIO
from urllib.parse import quote

import httpx

from . import file_store, shared_storage

logger = logging.getLogger(__name__)

_FOLDER = ("tmp_work", "tmp")
_NAME = re.compile(r"knowledge-[0-9a-f]{32}\.pdf")
_ABANDONED_SECONDS = 24 * 3600
_MAX_FAILURES = 50

UNREADABLE = "Не вдалося прочитати PDF: файл пошкоджений або захищений паролем"
NO_TEXT = "У PDF немає тексту: сторінки, імовірно, скановані. Розпізнайте текст і завантажте його"
NOT_SAVED = "Текст прочитано, але не вдалося зберегти в пам'ять. Завантажте файл ще раз"
TIMED_OUT = "Обробка перервалася. Завантажте файл ще раз"

# task_id -> conversion shown to the person after its task left the queue.
# shortcut: lost when CORE restarts, move to the store when the failures must survive it.
_finished: dict[str, dict] = {}


def store(source: BinaryIO, limit: int) -> dict:
    root = shared_storage.SHARE_ROOT
    for index in range(1, len(_FOLDER) + 1):
        try:
            file_store.mkdir(root, _FOLDER[:index])
        except FileExistsError:
            pass
    _drop_abandoned()
    name = f"knowledge-{secrets.token_hex(16)}.pdf"
    saved = file_store.upload(root, (*_FOLDER, name), source, root.joinpath(*_FOLDER), limit, overwrite=False)
    return {"name": name, **saved}


def discard(name: str) -> None:
    if not _NAME.fullmatch(name):
        return
    try:
        file_store.remove(shared_storage.SHARE_ROOT, (*_FOLDER, name))
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.warning("Processed PDF not removed: name=%s reason=%s", name, error)


def open_source(name: str) -> BinaryIO:
    if not _NAME.fullmatch(name):
        raise FileNotFoundError(name)
    return file_store.open_download(shared_storage.SHARE_ROOT, (*_FOLDER, name))


def _drop_abandoned() -> None:
    """A CORE restart during the last step leaves a PDF nobody will ask for again."""
    from .knowledge_dispatch import pdf_tasks
    waiting = {task["pdf"]["name"] for task, _ in pdf_tasks()}
    for path in shared_storage.SHARE_ROOT.joinpath(*_FOLDER).glob("knowledge-*.pdf"):
        try:
            if path.name not in waiting and time.time() - path.lstat().st_mtime > _ABANDONED_SECONDS:
                discard(path.name)
        except FileNotFoundError:
            pass


def _view(task_id: str, task: dict, status: str, error: str = "") -> dict:
    return {"task_id": task_id, "character_id": task["character_id"], "brand_id": task["brand_id"],
            "title": task["pdf"]["title"], "status": status, "error": error}


def conversions(character_id: str, brand_id: str) -> list[dict]:
    from .knowledge_dispatch import pdf_tasks
    items = {task["task_id"]: _view(task["task_id"], task, status) for task, status in pdf_tasks()}
    items.update(_finished)
    return [{key: item[key] for key in ("task_id", "title", "status", "error")} for item in items.values()
            if item["character_id"] == character_id and item["brand_id"] == brand_id]


def forget_failures(character_id: str, brand_id: str) -> None:
    for task_id, item in list(_finished.items()):
        if (item["status"], item["character_id"], item["brand_id"]) == ("failed", character_id, brand_id):
            _finished.pop(task_id, None)


def saving(task_id: str, task: dict) -> None:
    _finished[task_id] = _view(task_id, task, "processing")


def fail(task_id: str, task: dict, error: str) -> None:
    logger.warning("PDF knowledge failed: character=%s reason=%s", task["character_id"], error)
    _finished.pop(task_id, None)
    _finished[task_id] = _view(task_id, task, "failed", error)
    failed = [key for key, item in list(_finished.items()) if item["status"] == "failed"]
    for key in failed[:-_MAX_FAILURES]:
        _finished.pop(key, None)
    discard(task["pdf"]["name"])


def complete(task_id: str, task: dict, extraction: dict | None) -> None:
    """Register the Markdown, hand over its fragments, remove the PDF. Never raises."""
    try:
        if extraction is None:
            error = UNREADABLE
        elif not extraction["chunks"] or not isinstance(extraction.get("markdown"), str):
            error = NO_TEXT
        else:
            error = "" if _save(task, extraction) else NOT_SAVED
    except Exception:
        logger.exception("PDF knowledge was not saved: character=%s", task["character_id"])
        error = NOT_SAVED
    if error:
        fail(task_id, task, error)
    else:
        discard(task["pdf"]["name"])
        _finished.pop(task_id, None)


def _save(task: dict, extraction: dict) -> bool:
    from .module.gateway import call_module
    from .module.knowledge_extraction import ingest
    pdf = task["pdf"]
    markdown = f"# {pdf['title']}\n\n{extraction['markdown']}".encode()
    digest = hashlib.sha256(markdown).hexdigest()
    try:
        answer = call_module(
            "characters", "POST", f"/characters/{quote(task['character_id'], safe='')}/knowledge/sources",
            params={"brand_id": task["brand_id"]}, extra_headers={"x-vertep-user": pdf["actor"]},
            json_body={"title": pdf["title"], "source_type": "markdown", "origin": pdf["filename"],
                       "data_base64": base64.b64encode(markdown).decode("ascii"),
                       "rights_status": pdf["rights_status"],
                       **({"metadata": {"canon": True}} if pdf["canon"] else {})})
    except (httpx.HTTPError, ValueError) as error:
        logger.warning("PDF knowledge source not registered: reason=%s", error)
        return False
    if answer is None or answer[0] >= 400 or not isinstance(answer[1], dict):
        logger.warning("PDF knowledge source rejected: status=%s", answer[0] if answer else "module not READY")
        return False
    source = answer[1]
    # The module is the authority: a repeated upload keeps the stored rights.
    if source.get("rights_status") not in {"owned", "licensed", "public_domain"}:
        return True
    fragments = {key: value for key, value in extraction.items() if key != "markdown"}
    return ingest({"character_id": task["character_id"], "brand_id": task["brand_id"],
                   "source_id": source["source_id"]}, {**fragments, "source_sha256": digest})
