"""Turns an uploaded document into plain text, which becomes part of the ticket."""

import io
import zipfile
from xml.etree import ElementTree

from pypdf import PdfReader

MAX_FILE = 10_000_000  # bytes of one upload
MAX_TEXT = 150_000  # characters of all documents in one ticket, about 50 pages
MAX_XML = 50_000_000  # bytes of a Word text once it is unpacked
MARK = "=== Document: "  # the page looks for lines like "=== Document: plan.pdf ==="
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def clean_name(name: str) -> str:
    """One short line, so that a file name cannot look like something else in the ticket."""
    line = "".join(c if c.isprintable() else " " for c in name).replace("===", " ")
    return " ".join(line.split())[:150].strip() or "document"


def read(name: str, data: bytes) -> str:
    """The text of a PDF, a Word file or a text file. ValueError says what to do instead."""
    name = clean_name(name)
    kind = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if len(data) > MAX_FILE:
        raise ValueError(f"{name} is larger than {MAX_FILE // 1_000_000} MB")
    if kind == "pdf":
        text = _pdf(name, data)
    elif kind == "docx":
        text = _word(name, data)
    else:
        text = _plain(name, kind, data)
    text = text.replace("\0", "").strip()
    if not text:
        hint = ". If it is a scan, its pages are pictures" if kind == "pdf" else ""
        raise ValueError(f"There is no text in {name}{hint}")
    if len(text) > MAX_TEXT:
        raise ValueError(f"{name} is too long ({len(text):,} characters, limit {MAX_TEXT:,})")
    return text


def _pdf(name: str, data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ValueError(f"{name} has a password. Save a copy without one")
        parts: list[str] = []
        size = 0
        for page in reader.pages:
            parts.append(page.extract_text())
            size += len(parts[-1])
            if size > MAX_TEXT:  # too long anyway, so do not read the rest
                break
        return "\n\n".join(parts)
    except ValueError:
        raise
    except Exception as e:  # broken files make the reader fail in many ways
        raise ValueError(f"{name} could not be read as a PDF") from e


def _word(name: str, data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z, z.open("word/document.xml") as f:
            xml = f.read(MAX_XML + 1)
        if len(xml) > MAX_XML or b"<!DOCTYPE" in xml:  # Word never writes a DOCTYPE
            raise ValueError
        root = ElementTree.fromstring(xml)  # noqa: S314 - no DOCTYPE, so no entities
    except (zipfile.BadZipFile, KeyError, RuntimeError, ElementTree.ParseError, ValueError) as e:
        raise ValueError(f"{name} could not be read as a Word file") from e
    signs = {WORD + "tab": "\t", WORD + "br": "\n"}
    lines = [
        "".join(n.text or "" if n.tag == WORD + "t" else signs.get(n.tag, "") for n in p.iter())
        for p in root.iter(WORD + "p")
    ]
    return "\n".join(lines)


def _plain(name: str, kind: str, data: bytes) -> str:
    try:
        text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        text = "\0"
    if "\0" in text or kind == "rtf":
        raise ValueError(f"{name} cannot be read. Use a PDF, a Word file (.docx) or a text file")
    return text


def join(body: str, docs: list[tuple[str, str]]) -> str:
    """The ticket text with every document below it."""
    if sum(len(text) for _, text in docs) > MAX_TEXT:
        raise ValueError(f"The documents are too long together (limit {MAX_TEXT:,} characters)")
    return "\n\n".join(
        [*([body] if body else []), *(f"{MARK}{clean_name(n)} ===\n{text}" for n, text in docs)]
    )
