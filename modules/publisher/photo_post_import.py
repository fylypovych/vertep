"""Deterministic, bounded DOCX + JPEG bulk import; no filesystem extraction."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from stat import S_ISLNK
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from PIL import Image, UnidentifiedImageError

from publishers.photo_contract import MAX_PHOTO_BYTES

DOCUMENT_LIMIT = 4 * 1024 * 1024
ARCHIVE_LIMIT = 128 * 1024 * 1024
IMAGE_LIMIT = MAX_PHOTO_BYTES
MAX_ROWS = 1000
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class PhotoImportError(ValueError):
    """Invalid batch container or Word template."""


@dataclass(frozen=True)
class ImportRow:
    key: str
    text: str
    filename: str
    status: str
    error: str | None = None
    photo: bytes | None = None


def _safe_name(filename: str) -> str:
    if "\\" in filename or ":" in filename or any(ord(char) < 32 for char in filename):
        raise PhotoImportError("invalid_archive_path")
    if any(part in {"", ".", ".."} for part in filename.split("/")):
        raise PhotoImportError("invalid_archive_path")
    return PurePosixPath(filename).name.casefold()


def _word_rows(document: bytes) -> list[tuple[str, str]]:
    if len(document) > DOCUMENT_LIMIT:
        raise PhotoImportError("document_too_large")
    try:
        with ZipFile(BytesIO(document)) as archive:
            parts = [entry for entry in archive.infolist() if entry.filename == "word/document.xml"]
            if len(parts) != 1 or parts[0].file_size > DOCUMENT_LIMIT:
                raise PhotoImportError("invalid_document")
            xml = archive.read(parts[0])
        if b"\x00" in xml or b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
            raise PhotoImportError("invalid_document")
        root = ET.fromstring(xml)
    except (BadZipFile, ET.ParseError, OSError, RuntimeError) as exc:
        raise PhotoImportError("invalid_document") from exc
    tables = root.findall(f"./{_W}body/{_W}tbl")
    if len(tables) != 1:
        raise PhotoImportError("expected_one_posts_table")
    rows = tables[0].findall(f"./{_W}tr")
    if not 2 <= len(rows) <= MAX_ROWS + 1:
        raise PhotoImportError("invalid_row_count")

    def read_row(row: ET.Element) -> tuple[str, str]:
        cells = row.findall(f"./{_W}tc")
        if len(cells) != 2 or any(cell.find(f".//{_W}tbl") is not None for cell in cells):
            raise PhotoImportError("expected_two_columns")
        file_name, text = (
            "\n".join(
                "".join(part.text or "" for part in paragraph.iter(f"{_W}t"))
                for paragraph in cell.findall(f"./{_W}p")
            ).strip()
            for cell in cells
        )
        return file_name, text

    if tuple(item.casefold() for item in read_row(rows[0])) not in {
        ("filename", "text"),
        ("файл", "текст"),
    }:
        raise PhotoImportError("expected_filename_and_text_headers")
    return [read_row(row) for row in rows[1:]]


def _image_entries(archive: ZipFile) -> dict[str, list]:
    entries: dict[str, list] = {}
    files = archive.infolist()
    if len(files) > MAX_ROWS * 2 or sum(file.file_size for file in files) > ARCHIVE_LIMIT:
        raise PhotoImportError("archive_too_large")
    for file in files:
        if file.is_dir():
            continue
        name = _safe_name(file.filename)
        if file.flag_bits & 1 or S_ISLNK(file.external_attr >> 16):
            raise PhotoImportError("unsupported_archive_entry")
        entries.setdefault(name, []).append(file)
    return entries


def verify_jpeg(photo: bytes) -> None:
    try:
        with Image.open(BytesIO(photo), formats=["JPEG"]) as image:
            if image.width * image.height > 25_000_000:
                raise PhotoImportError("unsupported_image")
            image.verify()
        with Image.open(BytesIO(photo), formats=["JPEG"]) as image:
            image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise PhotoImportError("unsupported_image") from exc


def single_post(text: str, filename: str, photo: bytes) -> ImportRow:
    """One post typed in the panel; the same limits as a row of the import table."""
    caption = text.strip()
    if not caption or len(caption) > 2200:
        raise PhotoImportError("invalid_text_or_filename")
    verify_jpeg(photo)
    return ImportRow(sha256(caption.encode("utf-8") + b"\x00" + photo).hexdigest(), caption,
                     photo_name(filename), "ready", photo=photo)


def photo_name(filename: str) -> str:
    return filename.replace("\\", "/").rsplit("/", 1)[-1][-255:] or "photo.jpg"


def parse_photo_import(document: bytes, images: bytes, known: set[str]) -> list[ImportRow]:
    """Accept an exact filename mapping and identify duplicates without saving bytes."""
    if len(images) > ARCHIVE_LIMIT:
        raise PhotoImportError("archive_too_large")
    rows = _word_rows(document)
    seen = set(known)
    verdicts = []
    try:
        with ZipFile(BytesIO(images)) as archive:
            entries = _image_entries(archive)
            image_cache: dict[str, bytes] = {}
            for number, (filename, caption) in enumerate(rows, start=1):
                key = str(number)
                try:
                    if not filename or len(filename) > 255 or not caption or len(caption) > 2200:
                        raise PhotoImportError("invalid_text_or_filename")
                    name = _safe_name(filename)
                    if filename.casefold() != name:
                        raise PhotoImportError("expected_filename_only")
                    candidates = entries.get(name, [])
                    if not candidates:
                        raise PhotoImportError("photo_not_found")
                    if len(candidates) != 1:
                        raise PhotoImportError("ambiguous_photo")
                    source = candidates[0]
                    if not name.endswith((".jpg", ".jpeg")) or source.file_size > IMAGE_LIMIT:
                        raise PhotoImportError("unsupported_image")
                    if name not in image_cache:
                        photo = archive.read(source)
                        verify_jpeg(photo)
                        image_cache[name] = photo
                    photo = image_cache[name]
                    key = sha256(caption.encode("utf-8") + b"\x00" + photo).hexdigest()
                    if key in seen:
                        verdicts.append(ImportRow(key, caption, filename, "duplicate"))
                    else:
                        verdicts.append(ImportRow(key, caption, filename, "ready", photo=photo))
                        seen.add(key)
                except PhotoImportError as exc:
                    verdicts.append(ImportRow(key, caption, filename, "error", str(exc)))
    except (BadZipFile, OSError, RuntimeError, NotImplementedError) as exc:
        raise PhotoImportError("invalid_archive") from exc
    return verdicts
