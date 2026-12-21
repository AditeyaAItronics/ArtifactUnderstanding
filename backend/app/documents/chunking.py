"""Split document text into overlapping chunks on paragraph boundaries.

Chunks feed the long-document analysis (map-reduce) and in-document search for chat.
Each chunk after the first starts with the tail of the previous chunk, so a sentence
that straddles a boundary is still findable whole in at least one chunk.
"""

import re

DEFAULT_MAX_CHARS = 2000
DEFAULT_OVERLAP = 200

_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


def chunk_text(
    text: str, max_chars: int = DEFAULT_MAX_CHARS, overlap: int = DEFAULT_OVERLAP
) -> list[str]:
    if not 0 <= overlap < max_chars // 2:
        raise ValueError("overlap must be smaller than half of max_chars")
    text = text.strip()
    if not text:
        return []

    body_max = max_chars - overlap - 1  # room for the overlap and its separator
    bodies = _pack(_units(text, body_max), body_max)

    chunks = [bodies[0]]
    for previous, body in zip(bodies, bodies[1:], strict=False):
        chunks.append(f"{_tail(previous, overlap)}\n{body}")
    return chunks


def _units(text: str, limit: int) -> list[str]:
    """Paragraphs, with any paragraph longer than `limit` split between words."""
    units: list[str] = []
    for paragraph in _PARAGRAPH_BREAK.split(text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= limit:
            units.append(paragraph)
            continue
        current = ""
        for word in paragraph.split():
            while len(word) > limit:  # a single token longer than a chunk: hard split
                if current:
                    units.append(current)
                    current = ""
                units.append(word[:limit])
                word = word[limit:]
            candidate = f"{current} {word}" if current else word
            if len(candidate) > limit:
                units.append(current)
                current = word
            else:
                current = candidate
        if current:
            units.append(current)
    return units


def _pack(units: list[str], limit: int) -> list[str]:
    """Greedily join consecutive units into bodies of at most `limit` characters."""
    bodies: list[str] = []
    current = ""
    for unit in units:
        candidate = f"{current}\n\n{unit}" if current else unit
        if len(candidate) > limit and current:
            bodies.append(current)
            current = unit
        else:
            current = candidate
    if current:
        bodies.append(current)
    return bodies


def _tail(text: str, size: int) -> str:
    """The last ~`size` characters, starting at a word boundary when possible."""
    if size == 0:
        return ""
    if len(text) <= size:
        return text
    tail = text[-size:]
    space = tail.find(" ")
    if 0 <= space < len(tail) - 1:
        tail = tail[space + 1 :]
    return tail
