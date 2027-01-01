import io
import zipfile

import pytest
from pypdf import PdfWriter
from test_ui import client

from factory import docs

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def word(xml: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml", xml)
    return out.getvalue()


def paragraphs(*texts: str) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in texts)
    return word(f"<w:document {W}><w:body>{body}</w:body></w:document>")


def pdf(text: str) -> bytes:
    """The smallest PDF with one line of text."""
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    parts = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, places = b"%PDF-1.4\n", []
    for i, part in enumerate(parts, 1):
        places.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (i, part)
    table = b"".join(b"%010d 00000 n \n" % p for p in places)
    return (
        out + b"xref\n0 6\n0000000000 65535 f \n" + table
        + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)
    )  # fmt: skip


def empty_pdf(password: str = "") -> bytes:
    writer, out = PdfWriter(), io.BytesIO()
    writer.add_blank_page(100, 100)
    if password:
        writer.encrypt(password, algorithm="RC4-128")
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize(
    ("name", "data", "text"),
    [
        ("plan.pdf", pdf("Build a shop"), "Build a shop"),
        ("Plan.DOCX", paragraphs("Build a shop", "with a cart"), "Build a shop\nwith a cart"),
        ("plan.md", "\ufeff# Café\n".encode(), "# Café"),
        ("plan.txt", "Café".encode("utf-16"), "Café"),
    ],
)
def test_reads_each_kind_of_document(name, data, text):
    assert docs.read(name, data) == text


@pytest.mark.parametrize(
    ("name", "data", "why"),
    [
        ("scan.pdf", empty_pdf(), "no text in scan.pdf. If it is a scan"),
        ("locked.pdf", empty_pdf("secret"), "has a password"),
        ("broken.pdf", b"not a pdf", "could not be read as a PDF"),
        ("broken.docx", b"not a zip", "could not be read as a Word file"),
        ("bomb.docx", word('<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>'), "could not be read"),
        ("old.doc", b"\xd0\xcf\x11\xe0\x00", "Use a PDF"),
        ("note.rtf", b"{\\rtf1 hi}", "Use a PDF"),
        ("empty.txt", b"  ", "no text in empty.txt"),
        ("long.txt", b"a" * (docs.MAX_TEXT + 1), "too long"),
        ("big.txt", b"a" * (docs.MAX_FILE + 1), "larger than 10 MB"),
    ],
)
def test_says_what_is_wrong_with_a_document(name, data, why):
    with pytest.raises(ValueError, match=why):
        docs.read(name, data)


def test_uploaded_document_reaches_the_agent(kit):
    c = client(kit)
    sent = c.post("/docs-text", params={"name": "plan.pdf"}, content=pdf("Sell red shoes"))
    assert sent.json() == {"name": "plan.pdf", "text": "Sell red shoes"}
    ticket = {"repo": "demo", "title": "Build my shop", "body": "Keep it small"}
    job = c.post("/jobs", json={**ticket, "docs": [sent.json()]}).json()
    assert job["body"] == "Keep it small\n\n=== Document: plan.pdf ===\nSell red shoes"
    kit.worker.tick()
    assert "Keep it small" in kit.agent.calls[0][1]
    assert "Sell red shoes" in kit.agent.calls[0][1]


def test_upload_needs_the_token_and_has_limits(kit):
    c = client(kit)
    url = "/docs-text?name=a.txt"
    assert c.post(url, content=b"a" * (docs.MAX_FILE + 1)).status_code == 422
    assert "no text" in c.post(url, content=b"").json()["detail"]
    half = {"name": "a.txt", "text": "a" * (docs.MAX_TEXT // 2 + 1)}
    ticket = {"repo": "demo", "title": "Build my shop", "docs": [half, half]}
    answer = c.post("/jobs", json=ticket)
    assert answer.status_code == 422 and "too long together" in answer.json()["detail"]
    del c.headers["Authorization"]
    assert c.post(url, content=b"hi").status_code in (401, 403)


def test_a_file_name_stays_one_short_line():
    assert docs.clean_name("a\n=== Document: b ===\n.txt") == "a Document: b .txt"
    assert docs.clean_name("\n") == "document"
