import pytest

from app.documents.extraction import (
    DocumentKind,
    InvalidFileError,
    UnsupportedFileError,
    clean_filename,
    extract,
    normalize_text,
)
from tests.documents.samples import (
    make_blank_pdf,
    make_docx,
    make_docx_zip_bomb,
    make_encrypted_pdf,
    make_pdf,
)

MAX = 1_000_000


def test_pdf_text_from_every_page() -> None:
    data = make_pdf(["Master services agreement", "Termination needs 60 days notice"])

    result = extract("contract.pdf", data, max_chars=MAX)

    assert result.kind is DocumentKind.PDF
    assert result.failure is None
    assert "Master services agreement" in result.text
    assert "Termination needs 60 days notice" in result.text


def test_password_protected_pdf_is_rejected() -> None:
    data = make_encrypted_pdf("secret plans", user_password="hunter2")

    with pytest.raises(InvalidFileError, match="Password-protected"):
        extract("locked.pdf", data, max_chars=MAX)


def test_pdf_encrypted_without_open_password_is_read() -> None:
    data = make_encrypted_pdf("readable but restricted", user_password="")

    result = extract("restricted.pdf", data, max_chars=MAX)

    assert "readable but restricted" in result.text


def test_pdf_without_text_layer_is_a_failed_document_not_an_error() -> None:
    result = extract("scan.pdf", make_blank_pdf(), max_chars=MAX)

    assert result.text == ""
    assert result.failure == "No selectable text. Scanned PDFs aren't supported yet."


def test_corrupt_pdf_is_rejected() -> None:
    with pytest.raises(InvalidFileError, match="couldn't be read"):
        extract("broken.pdf", b"%PDF-1.4\nthis is not really a pdf", max_chars=MAX)


def test_docx_paragraphs_and_tables() -> None:
    data = make_docx(
        ["Employee handbook", "Vacation: 25 days"],
        table=[["Benefit", "Value"], ["Pension", "5%"]],
    )

    result = extract("handbook.docx", data, max_chars=MAX)

    assert result.kind is DocumentKind.DOCX
    for expected in ("Employee handbook", "Vacation: 25 days", "Pension", "5%"):
        assert expected in result.text


def test_docx_zip_bomb_is_rejected() -> None:
    with pytest.raises(InvalidFileError, match="too large"):
        extract("bomb.docx", make_docx_zip_bomb(), max_chars=MAX)


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("photo.png", b"\x89PNG\r\n\x1a\nrest"),
        ("program.exe", b"MZ\x90\x00"),
        ("no-extension", b"hello"),
        ("disguised.pdf", make_docx(["really a docx"])),
        ("disguised.docx", make_pdf(["really a pdf"])),
        ("binary.txt", b"abc\x00\x01\x02def"),
        ("notes.zip.txt", b"PK\x03\x04" + b"\x00" * 30),
    ],
)
def test_unsupported_or_mismatched_files_are_rejected(filename: str, data: bytes) -> None:
    with pytest.raises(UnsupportedFileError):
        extract(filename, data, max_chars=MAX)


def test_utf8_text() -> None:
    result = extract("notes.txt", "Café meeting ✓ 東京".encode(), max_chars=MAX)

    assert result.kind is DocumentKind.TEXT
    assert result.text == "Café meeting ✓ 東京"


def test_legacy_encoded_text_is_decoded() -> None:
    text = "Le café est très célèbre à Paris, déjà réservé pour le comité."
    result = extract("notes.txt", text.encode("cp1252"), max_chars=MAX)

    assert result.text == text


@pytest.mark.parametrize(
    ("text", "encoding"),
    [
        ("Привет, как дела? Это тестовый документ о квартальном отчёте.", "cp1251"),
        ("Zażółć gęślą jaźń, to jest test polskiego tekstu w dokumencie.", "cp1250"),
        ("“Smart quotes” – and an em dash — cost €10…", "cp1252"),
    ],
)
def test_other_legacy_encodings_are_decoded(text: str, encoding: str) -> None:
    result = extract("notes.txt", text.encode(encoding), max_chars=MAX)

    assert result.text == text


def test_utf16_text_with_bom() -> None:
    result = extract("notes.txt", "Quarterly review".encode("utf-16"), max_chars=MAX)

    assert result.text == "Quarterly review"


@pytest.mark.parametrize("filename", ["README.md", "notes.markdown", "Notes.MD"])
def test_markdown_kept_as_text(filename: str) -> None:
    result = extract(filename, b"# Roadmap\n\n- hire two engineers", max_chars=MAX)

    assert result.kind is DocumentKind.MARKDOWN
    assert result.text == "# Roadmap\n\n- hire two engineers"


def test_empty_text_file_is_a_failed_document() -> None:
    result = extract("empty.txt", b"   \n\n  ", max_chars=MAX)

    assert result.failure == "The document has no text."


def test_too_much_text_is_rejected() -> None:
    with pytest.raises(InvalidFileError, match="more than 100 characters"):
        extract("long.txt", b"word " * 100, max_chars=100)


def test_normalize_text() -> None:
    raw = "Title\r\n\r\n\r\n\r\nLine  with \t tabs\x00\n   \nEnd   "

    assert normalize_text(raw) == "Title\n\nLine with tabs\n\nEnd"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\me\\report.pdf", "report.pdf"),
        ("bad\x00name\x1f.md", "badname.md"),
        ("  spaced name .txt ", "spaced name .txt"),
        ("a" * 300 + ".pdf", "a" * 196 + ".pdf"),
    ],
)
def test_clean_filename(raw: str, expected: str) -> None:
    assert clean_filename(raw) == expected
