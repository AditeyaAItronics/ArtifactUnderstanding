"""Turn an uploaded file into plain text.

Only the extracted text is kept; the uploaded bytes are discarded after this runs.
File type is decided by extension AND checked against the file's content, so a renamed
file is rejected rather than handed to the wrong parser.
"""

import codecs
import io
import re
import zipfile
from dataclasses import dataclass
from enum import StrEnum

import docx
from charset_normalizer import from_bytes
from pypdf import PdfReader

MAX_PDF_PAGES = 2000
MAX_DOCX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_DOCX_ENTRIES = 5000
MIN_PDF_TEXT_CHARS = 10
MAX_FILENAME_LENGTH = 200

SUPPORTED_MESSAGE = "Only PDF, Word (.docx), text, and Markdown files are supported."


class DocumentKind(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    TEXT = "text"
    MARKDOWN = "markdown"


MIME_TYPES = {
    DocumentKind.PDF: "application/pdf",
    DocumentKind.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    DocumentKind.TEXT: "text/plain",
    DocumentKind.MARKDOWN: "text/markdown",
}

EXTENSIONS = {
    ".pdf": DocumentKind.PDF,
    ".docx": DocumentKind.DOCX,
    ".txt": DocumentKind.TEXT,
    ".md": DocumentKind.MARKDOWN,
    ".markdown": DocumentKind.MARKDOWN,
}


class RejectedFileError(Exception):
    status_code = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class UnsupportedFileError(RejectedFileError):
    status_code = 415


class InvalidFileError(RejectedFileError):
    status_code = 400


@dataclass(frozen=True)
class Extracted:
    kind: DocumentKind
    text: str
    # Set when the file is valid but has no usable text: stored as a failed document,
    # so the user sees why, instead of a rejected upload.
    failure: str | None = None


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_SPACES = re.compile(r"[ \t\f\v\u00a0]+")
_BLANK_LINES = re.compile(r"\n{3,}")


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text)
    lines = (_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def clean_filename(name: str) -> str:
    base = re.split(r"[\\/]", name)[-1]
    base = "".join(ch for ch in base if ch.isprintable()).strip()
    if not base:
        return "document"
    if len(base) > MAX_FILENAME_LENGTH:
        stem, dot, extension = base.rpartition(".")
        if dot and 0 < len(extension) <= 10:
            base = stem[: MAX_FILENAME_LENGTH - len(extension) - 1] + "." + extension
        else:
            base = base[:MAX_FILENAME_LENGTH]
    return base


def detect_kind(filename: str) -> DocumentKind:
    _, dot, extension = filename.lower().rpartition(".")
    kind = EXTENSIONS.get(f".{extension}") if dot else None
    if kind is None:
        raise UnsupportedFileError(SUPPORTED_MESSAGE)
    return kind


def extract(filename: str, data: bytes, *, max_chars: int) -> Extracted:
    kind = detect_kind(filename)
    if kind is DocumentKind.PDF:
        text = _pdf_text(data)
    elif kind is DocumentKind.DOCX:
        text = _docx_text(data)
    else:
        text = _decode_text(data)

    text = normalize_text(text)
    if len(text) > max_chars:
        raise InvalidFileError(
            f"This document has more than {max_chars:,} characters of text, "
            "which is more than we support."
        )
    if kind is DocumentKind.PDF and len(re.sub(r"\s", "", text)) < MIN_PDF_TEXT_CHARS:
        return Extracted(kind, "", "No selectable text. Scanned PDFs aren't supported yet.")
    if not text:
        return Extracted(kind, "", "The document has no text.")
    return Extracted(kind, text)


def _pdf_text(data: bytes) -> str:
    if b"%PDF-" not in data[:1024]:
        raise UnsupportedFileError("This file isn't a PDF. " + SUPPORTED_MESSAGE)
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise InvalidFileError(
                "Password-protected PDFs aren't supported. Remove the password and upload again."
            )
        if len(reader.pages) > MAX_PDF_PAGES:
            raise InvalidFileError(f"PDFs with more than {MAX_PDF_PAGES:,} pages aren't supported.")
        return "\n\n".join(page.extract_text() or "" for page in reader.pages)
    except RejectedFileError:
        raise
    except Exception as error:  # Damaged PDFs fail in many ways inside the parser.
        raise InvalidFileError("This PDF couldn't be read. It may be damaged.") from error


def _docx_text(data: bytes) -> str:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise UnsupportedFileError(
            "This file isn't a Word document. " + SUPPORTED_MESSAGE
        ) from error
    with archive:
        entries = archive.infolist()
        if "word/document.xml" not in archive.namelist():
            raise UnsupportedFileError("This file isn't a Word document. " + SUPPORTED_MESSAGE)
        unpacked = sum(entry.file_size for entry in entries)
        if len(entries) > MAX_DOCX_ENTRIES or unpacked > MAX_DOCX_UNPACKED_BYTES:
            raise InvalidFileError("This Word file is too large once unpacked.")
    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as error:  # Damaged .docx files fail in many ways inside the parser.
        raise InvalidFileError("This Word file couldn't be read. It may be damaged.") from error

    parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            cells: list[str] = []
            for cell in row.cells:
                if not cells or cells[-1] != cell.text:  # merged cells repeat their text
                    cells.append(cell.text)
            parts.append(" | ".join(cells))
    return "\n".join(parts)


_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def _decode_text(data: bytes) -> str:
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError as error:
                raise UnsupportedFileError("This file couldn't be read as text.") from error
    if b"\x00" in data:
        raise UnsupportedFileError("This file looks binary, not text. " + SUPPORTED_MESSAGE)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    western = _as_western_european(data)
    if western is not None:
        return western
    best = from_bytes(data).best()
    if best is None:
        raise UnsupportedFileError("This file couldn't be read as text.")
    return str(best)


_WESTERN_PUNCTUATION = frozenset("‘’‚“”„–—…€•™°§©®«»·¡¿ºª£¥¢")
MAX_ACCENTED_LETTER_RATIO = 0.3


def _as_western_european(data: bytes) -> str | None:
    """Decode as Windows-1252 when the result plainly reads as Western European text.

    Statistical detection is unreliable on short Western text (it often picks a Central
    European code page and garbles accents), while legacy files from Western users are
    overwhelmingly cp1252. Accept cp1252 only if every non-ASCII character is a letter or
    common typographic punctuation and accented letters are a minority of all letters,
    which rules out Cyrillic, Greek, and Central European text.
    """
    try:
        text = data.decode("cp1252")
    except UnicodeDecodeError:
        return None
    non_ascii = [ch for ch in text if ord(ch) > 127]
    if any(not ch.isalpha() and ch not in _WESTERN_PUNCTUATION for ch in non_ascii):
        return None
    letters = sum(ch.isalpha() for ch in text)
    accented = sum(ch.isalpha() for ch in non_ascii)
    if letters == 0 or accented / letters > MAX_ACCENTED_LETTER_RATIO:
        return None
    return text
