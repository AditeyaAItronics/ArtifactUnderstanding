"""Library listing, full-text search, filters and facets.

Content is searched per chunk (one tsvector over a whole large document could exceed
Postgres's 1 MB tsvector limit); a document's content score is its best chunk, which also
supplies the snippet. Filenames are matched both by full-text search (weight A) and by
plain substring, so partial names like "q4-rep" work.

Every query runs in a tenant session (RLS) and also filters on user_id explicitly.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import ColumnElement, Select, and_, case, func, literal, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.chat.repository import activity
from app.db.models import Analysis, Document, DocumentChunk

Sort = Literal["newest", "relevance", "recent_chat"]
Status = Literal["pending", "analyzing", "ready", "failed"]

# Control characters can't occur in stored text (stripped at extraction), so they mark
# highlights unambiguously. Snippets leave this module as plain segments, never as HTML.
HIGHLIGHT_START = "\x02"
HIGHLIGHT_STOP = "\x03"
HEADLINE_OPTIONS = (
    f"StartSel={HIGHLIGHT_START}, StopSel={HIGHLIGHT_STOP}, "
    'MaxWords=30, MinWords=12, MaxFragments=2, FragmentDelimiter=" … "'
)
FILENAME_SUBSTRING_BONUS = 0.2
ENGLISH: ColumnElement[Any] = literal_column("'english'::regconfig")


@dataclass(frozen=True)
class Filters:
    q: str | None = None
    tag: str | None = None
    doc_type: str | None = None
    status: Status | None = None
    sort: Sort | None = None


@dataclass(frozen=True)
class Hit:
    document: Document
    tags: list[str] | None
    doc_type: str | None
    # Highlighted excerpt as (text, is_match) parts; None for filename-only matches.
    snippet: list[tuple[str, bool]] | None
    chat_message_count: int
    last_chat_at: datetime | None


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def snippet_parts(headline: str) -> list[tuple[str, bool]]:
    parts: list[tuple[str, bool]] = []
    pattern = (
        f"({re.escape(HIGHLIGHT_START)}[^{re.escape(HIGHLIGHT_STOP)}]*{re.escape(HIGHLIGHT_STOP)})"
    )
    for piece in re.split(pattern, headline):
        if not piece:
            continue
        match = piece.startswith(HIGHLIGHT_START)
        text = piece.replace(HIGHLIGHT_START, "").replace(HIGHLIGHT_STOP, "")
        if text:
            parts.append((text, match))
    return parts


async def search_documents(
    session: AsyncSession,
    user_id: uuid.UUID,
    filters: Filters,
    *,
    page: int,
    page_size: int,
) -> tuple[list[Hit], int]:
    q = (filters.q or "").strip()
    analysis_join = and_(Analysis.document_id == Document.id, Analysis.user_id == Document.user_id)
    conditions: list[ColumnElement[bool]] = [Document.user_id == user_id]
    if filters.tag:
        conditions.append(Analysis.tags.contains([filters.tag]))
    if filters.doc_type:
        conditions.append(Analysis.doc_type == filters.doc_type)
    if filters.status:
        conditions.append(Document.status == filters.status)

    chats = activity(user_id).subquery()
    columns: list[Any] = [
        Document,
        Analysis.tags,
        Analysis.doc_type,
        func.coalesce(chats.c.message_count, 0).label("chat_message_count"),
        chats.c.last_chat_at,
    ]
    statement: Select[Any]
    tsquery = func.websearch_to_tsquery(ENGLISH, q)
    if q:
        chunk_rank = func.ts_rank_cd(DocumentChunk.search_vector, tsquery)
        best_chunk = (
            select(
                DocumentChunk.document_id,
                DocumentChunk.id.label("chunk_id"),
                chunk_rank.label("rank"),
            )
            .where(
                DocumentChunk.user_id == user_id,
                DocumentChunk.search_vector.op("@@")(tsquery),
            )
            .distinct(DocumentChunk.document_id)
            .order_by(DocumentChunk.document_id, chunk_rank.desc(), DocumentChunk.ordinal)
            .subquery()
        )
        name_substring = Document.filename.ilike(f"%{_escape_like(q)}%", escape="\\")
        score = (
            func.coalesce(best_chunk.c.rank, 0)
            + func.ts_rank_cd(Document.search_vector, tsquery)
            + case((name_substring, FILENAME_SUBSTRING_BONUS), else_=0)
        )
        statement = (
            select(*columns, best_chunk.c.chunk_id, score.label("score"))
            .outerjoin(Analysis, analysis_join)
            .outerjoin(chats, chats.c.document_id == Document.id)
            .outerjoin(best_chunk, best_chunk.c.document_id == Document.id)
            .where(
                *conditions,
                or_(
                    best_chunk.c.document_id.is_not(None),
                    Document.search_vector.op("@@")(tsquery),
                    name_substring,
                ),
            )
        )
    else:
        statement = (
            select(*columns, literal(None).label("chunk_id"), literal(0).label("score"))
            .outerjoin(Analysis, analysis_join)
            .outerjoin(chats, chats.c.document_id == Document.id)
            .where(*conditions)
        )

    total = await session.scalar(
        select(func.count()).select_from(statement.with_only_columns(Document.id).subquery())
    )

    newest = (Document.created_at.desc(), Document.id.desc())
    order: tuple[Any, ...]
    if filters.sort == "recent_chat":
        # Documents with chats first, latest chat first; then the rest, newest first.
        order = (chats.c.last_chat_at.desc().nulls_last(), *newest)
    elif q and filters.sort != "newest":
        order = (literal_column("score").desc(), *newest)
    else:
        order = newest
    rows = (
        await session.execute(
            statement.options(defer(Document.text))
            .order_by(*order)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    headlines: dict[uuid.UUID, str] = {}
    chunk_ids = [row.chunk_id for row in rows if row.chunk_id is not None]
    if chunk_ids:
        result = await session.execute(
            select(
                DocumentChunk.id,
                func.ts_headline(ENGLISH, DocumentChunk.content, tsquery, HEADLINE_OPTIONS),
            ).where(DocumentChunk.id.in_(chunk_ids), DocumentChunk.user_id == user_id)
        )
        headlines = {chunk_id: headline for chunk_id, headline in result.tuples()}

    hits = [
        Hit(
            document=row[0],
            tags=row[1],
            doc_type=row[2],
            snippet=snippet_parts(headlines[row.chunk_id]) if row.chunk_id in headlines else None,
            chat_message_count=int(row.chat_message_count),
            last_chat_at=row.last_chat_at,
        )
        for row in rows
    ]
    return hits, int(total or 0)


async def facets(
    session: AsyncSession, user_id: uuid.UUID, *, limit: int = 100
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """The user's tags and document types, most used first."""
    tag = (
        select(func.unnest(Analysis.tags).label("value"))
        .where(Analysis.user_id == user_id)
        .subquery()
    )
    tag_count = func.count().label("count")
    tags = await session.execute(
        select(tag.c.value, tag_count)
        .group_by(tag.c.value)
        .order_by(tag_count.desc(), tag.c.value)
        .limit(limit)
    )
    type_count = func.count().label("count")
    doc_types = await session.execute(
        select(Analysis.doc_type, type_count)
        .where(Analysis.user_id == user_id)
        .group_by(Analysis.doc_type)
        .order_by(type_count.desc(), Analysis.doc_type)
    )
    return [(v, int(c)) for v, c in tags.tuples()], [(v, int(c)) for v, c in doc_types.tuples()]
