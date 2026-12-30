"""Title data and a small cover of a stored document, read without changing the file.

Files come from users: archive members are size-limited, XML with entities is refused
and PDF is opened by poppler in a separate, limited process.
"""
import base64
import io
import posixpath
import re
import subprocess
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree
from xml.parsers import expat

from PIL import Image

EXTENSIONS = {"pdf", "epub", "docx", "odt", "pptx", "xlsx"}
MAX_XML = 4 * 1024 * 1024
MAX_COVER = 25 * 1024 * 1024
MAX_PIXELS = 50_000_000
POPPLER = ["prlimit", "--as=1073741824", "--fsize=0"]


def _member(archive, name, limit):
    with archive.open(name) as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Archive member is too large")
    return data


def _refuse_entity(*_declaration):
    raise ValueError("XML entities are not accepted")


def _xml(archive, name):
    data = _member(archive, name, MAX_XML)
    # The parser itself reports declarations, so the encoding of the file cannot hide them.
    guard = expat.ParserCreate()
    guard.EntityDeclHandler = _refuse_entity
    guard.Parse(data, True)
    return ElementTree.fromstring(data)


def _texts(root):
    """First non-empty text of every element, by its name without the namespace."""
    values = {}
    for item in root.iter():
        name = item.tag.rsplit("}", 1)[-1]
        text = " ".join((item.text or "").split())
        if text:
            values.setdefault(name, text[:300])
    return values


def _cover(data):
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ValueError("Cover is too large")
        image.thumbnail((320, 480))
        output = io.BytesIO()
        image.convert("RGB").save(output, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode()


def _epub(archive):
    package = next(item.get("full-path") for item in _xml(archive, "META-INF/container.xml").iter()
                   if item.tag.endswith("rootfile"))
    root = _xml(archive, package)
    items = [item for item in root.iter() if item.tag.endswith("}item")]
    marked = next((item.get("content") for item in root.iter()
                   if item.tag.endswith("}meta") and item.get("name") == "cover"), None)
    cover = next((item for item in items if "cover-image" in (item.get("properties") or "").split()), None)
    if cover is None:
        cover = next((item for item in items if marked and item.get("id") == marked), None)
    name = posixpath.normpath(posixpath.join(posixpath.dirname(package), unquote(cover.get("href") or ""))) if cover is not None else None
    return _texts(root), name


def _office(archive):
    names = set(archive.namelist())
    source = next((name for name in ("docProps/core.xml", "meta.xml") if name in names), None)
    cover = next((name for name in ("docProps/thumbnail.jpeg", "docProps/thumbnail.png", "Thumbnails/thumbnail.png")
                  if name in names), None)
    return _texts(_xml(archive, source)) if source else {}, cover


def _poppler(handle, *command):
    handle.seek(0)
    return subprocess.run([*POPPLER, *command], stdin=handle, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=20, check=True).stdout


def _pdf(handle):
    values = {}
    for line in _poppler(handle, "pdfinfo", "-enc", "UTF-8", "/dev/stdin").decode("utf-8", "replace").splitlines():
        key, _, value = line.partition(":")
        if value.strip():
            values.setdefault(key.strip(), " ".join(value.split())[:300])
    info = {"title": values.get("Title"), "creator": values.get("Author"),
            "date": values.get("CreationDate"), "pages": values.get("Pages")}
    return info, _poppler(handle, "pdftoppm", "-f", "1", "-l", "1", "-singlefile", "-scale-to", "480", "-jpeg", "/dev/stdin")


def read(handle, extension):
    """Known fields only: a damaged or unusual document gives what could be read, never an error."""
    values, cover = {}, None
    try:
        if extension == "pdf":
            values, cover = _pdf(handle)
        else:
            with zipfile.ZipFile(handle) as archive:
                values, name = (_epub if extension == "epub" else _office)(archive)
                cover = _member(archive, name, MAX_COVER) if name else None
    except (OSError, ValueError, KeyError, StopIteration, RuntimeError, NotImplementedError,
            ElementTree.ParseError, expat.ExpatError, zipfile.BadZipFile, subprocess.SubprocessError):
        pass
    year = re.search(r"\b(1[4-9]|20)\d\d\b", values.get("date") or values.get("created") or values.get("creation-date") or "")
    result = {"title": values.get("title"), "author": values.get("creator") or values.get("initial-creator"),
              "publisher": values.get("publisher"), "language": values.get("language"),
              "year": year.group() if year else None, "pages": values.get("pages")}
    if cover:
        try:
            result["cover"] = _cover(cover)
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    return {key: value for key, value in result.items() if value}
