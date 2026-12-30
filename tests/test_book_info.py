import io
import subprocess
import zipfile

from PIL import Image

from core import book_info
from tests.test_file_manager_651 import api  # noqa: F401 - fixture

CONTAINER = '<container xmlns="c"><rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles></container>'
PACKAGE = """<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata>
<dc:title>Кайдашева сім’я</dc:title><dc:creator>Іван Нечуй-Левицький</dc:creator><dc:language>uk</dc:language>
<dc:date>1879-01-01</dc:date><meta name="cover" content="c1"/></metadata>
<manifest><item id="c1" href="img/my%20cover.png" media-type="image/png"/></manifest></package>"""


def archive(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in files.items():
            target.writestr(name, data)
    return output


def png(size=(900, 1200)):
    output = io.BytesIO()
    Image.new("RGB", size).save(output, "PNG")
    return output.getvalue()


def epub(package=PACKAGE, cover=None):
    return archive({"META-INF/container.xml": CONTAINER, "OPS/book.opf": package,
                    "OPS/img/my cover.png": cover or png()})


def test_epub_fields_and_a_small_cover():
    info = book_info.read(epub(), "epub")
    assert info.pop("cover").startswith("data:image/jpeg;base64,")
    assert info == {"title": "Кайдашева сім’я", "author": "Іван Нечуй-Левицький", "language": "uk", "year": "1879"}


def test_unsafe_or_damaged_documents_give_no_data_and_no_error(monkeypatch):
    assert book_info.read(io.BytesIO(b"not a zip"), "epub") == {}
    assert book_info.read(epub('<!DOCTYPE x [<!ENTITY a "aaaa">]>' + PACKAGE), "epub") == {}
    hidden = '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE x [<!ENTITY a "aaaa">]>' + PACKAGE
    assert book_info.read(epub(hidden.encode("utf-16")), "epub") == {}
    plain = '<?xml version="1.0" encoding="utf-16"?>' + PACKAGE
    assert book_info.read(epub(plain.encode("utf-16")), "epub")["year"] == "1879"
    assert book_info.read(archive({"docProps/core.xml": "<x"}), "docx") == {}
    assert "cover" not in book_info.read(epub(cover=b"text"), "epub")
    monkeypatch.setattr(book_info, "MAX_XML", 50)
    assert book_info.read(epub(), "epub") == {}


def test_pdf_is_read_by_a_limited_poppler_process(monkeypatch, tmp_path):
    calls = []
    def run(command, **options):
        calls.append(command)
        assert options["timeout"] and command[0] == "prlimit"
        out = b"Title:  Lys Mykyta\nAuthor: Franko\nCreationDate: Mon Jan 5 10:00:00 2015\nPages: 96\n" if "pdfinfo" in command else png()
        return subprocess.CompletedProcess(command, 0, out)
    monkeypatch.setattr(book_info.subprocess, "run", run)
    info = book_info.read(io.BytesIO(b"%PDF"), "pdf")
    assert info.pop("cover") and info == {"title": "Lys Mykyta", "author": "Franko", "year": "2015", "pages": "96"}
    assert len(calls) == 2


def test_endpoint_keeps_the_file_permissions(api):  # noqa: F811
    client, share, _ = api
    for brand in ("alpha", "beta"):
        (share / "library" / brand / "hero/day/book.epub").write_bytes(epub().getvalue())
    auth = ("editor", "Editor-pass-1")
    path = "library/{}/hero/day/book.epub"
    own = client.get("/api/files/book", params={"path": path.format("alpha")}, auth=auth)
    assert own.status_code == 200 and own.json()["year"] == "1879"
    assert client.get("/api/files/book", params={"path": path.format("beta")}, auth=auth).status_code == 403
    assert client.get("/api/files/book", params={"path": "library/alpha/hero/day/a.exe"}, auth=auth).status_code == 415
    assert client.get("/api/files/book", params={"path": "library/alpha/hero/day/none.pdf"}, auth=auth).status_code == 404
