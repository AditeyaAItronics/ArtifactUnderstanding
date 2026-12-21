import re

from app.documents.chunking import chunk_text


def paragraphs(count: int, words: int = 60) -> str:
    return "\n\n".join(" ".join(f"p{p}w{w}" for w in range(words)) for p in range(count))


def test_empty_text_has_no_chunks() -> None:
    assert chunk_text("   \n ") == []


def test_short_text_is_one_chunk() -> None:
    assert chunk_text("A short note.") == ["A short note."]


def test_chunks_respect_max_size() -> None:
    chunks = chunk_text(paragraphs(40), max_chars=500, overlap=80)

    assert len(chunks) > 5
    assert all(len(chunk) <= 500 for chunk in chunks)


def test_every_word_appears_in_some_chunk() -> None:
    text = paragraphs(30)

    chunks = chunk_text(text, max_chars=500, overlap=80)

    joined = " ".join(chunks)
    for word in text.split():
        assert word in joined


def test_consecutive_chunks_overlap() -> None:
    chunks = chunk_text(paragraphs(30), max_chars=500, overlap=80)

    for previous, current in zip(chunks, chunks[1:], strict=False):
        opening = current.split()[0]
        assert opening in previous, (opening, previous[-120:])


def test_long_paragraph_splits_between_words() -> None:
    text = " ".join(f"word{i}" for i in range(2000))

    chunks = chunk_text(text, max_chars=500, overlap=80)

    tokens = re.compile(r"^word\d+$")
    for chunk in chunks:
        assert all(tokens.match(token) for token in chunk.split())


def test_unbroken_token_is_hard_split() -> None:
    chunks = chunk_text("x" * 1200, max_chars=500, overlap=80)

    assert all(len(chunk) <= 500 for chunk in chunks)
    assert "".join(chunk.replace("\n", "") for chunk in chunks).count("x") >= 1200
