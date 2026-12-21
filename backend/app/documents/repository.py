"""Document queries. Every function takes a tenant session (RLS active) AND filters by
user_id explicitly: two independent layers, so a mistake in one doesn't leak data."""

import uuid
from typing import Literal

from sqlalchemy import ColumnElement, and_, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.db.models import Analysis, Document, DocumentChunk

ListedDocument = tuple[Document, list[str] | None, str | None]
ResetOutcome = Literal["ok", "not_found", "busy", "no_text"]


def _analysis_of_document() -> ColumnElement[bool]:
    return and_(Analysis.document_id == Document.id, Analysis.user_id == Document.user_id)


async def count_documents(session: AsyncSession, user_id: uuid.UUID) -> int:
    total = await session.scalar(
        select(func.count()).select_from(Document).where(Document.user_id == user_id)
    )
    return int(total or 0)


async def create_document(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    filename: str,
    mime_type: str,
    size_bytes: int,
    text: str,
    failure: str | None,
    chunks: list[str],
) -> Document:
    document = Document(
        user_id=user_id,
        filename=filename,
        mime_type=mime_type,
        size_bytes=size_bytes,
        char_count=len(text),
        text=text,
        status="failed" if failure else "pending",
        error=failure,
    )
    session.add(document)
    await session.flush()
    session.add_all(
        DocumentChunk(document_id=document.id, user_id=user_id, ordinal=ordinal, content=content)
        for ordinal, content in enumerate(chunks)
    )
    await session.flush()
    await session.refresh(document)
    return document


async def list_documents(
    session: AsyncSession, user_id: uuid.UUID, *, page: int, page_size: int
) -> tuple[list[ListedDocument], int]:
    """A page of documents with their analysis tags and type. The text itself is not loaded."""
    total = await count_documents(session, user_id)
    rows = await session.execute(
        select(Document, Analysis.tags, Analysis.doc_type)
        .outerjoin(Analysis, _analysis_of_document())
        .where(Document.user_id == user_id)
        .options(defer(Document.text))
        .order_by(Document.created_at.desc(), Document.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return [(document, tags, doc_type) for document, tags, doc_type in rows.tuples()], total


async def get_document_with_analysis(
    session: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID
) -> tuple[Document, Analysis | None] | None:
    row = (
        await session.execute(
            select(Document, Analysis)
            .outerjoin(Analysis, _analysis_of_document())
            .where(Document.id == document_id, Document.user_id == user_id)
            .options(defer(Document.text))
        )
    ).first()
    return (row[0], row[1]) if row else None


async def reset_for_analysis(
    session: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID
) -> ResetOutcome:
    """Put a finished document back in the queue: drop its analysis, status -> pending."""
    document = await session.scalar(
        select(Document)
        .where(Document.id == document_id, Document.user_id == user_id)
        .options(defer(Document.text))
        .with_for_update()
    )
    if document is None:
        return "not_found"
    if document.status in ("pending", "analyzing"):
        return "busy"
    if document.char_count == 0:
        return "no_text"
    await session.execute(
        delete(Analysis).where(Analysis.document_id == document_id, Analysis.user_id == user_id)
    )
    document.status = "pending"
    document.error = None
    document.attempts = 0
    return "ok"


async def get_document(
    session: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID
) -> Document | None:
    document: Document | None = await session.scalar(
        select(Document).where(Document.id == document_id, Document.user_id == user_id)
    )
    return document


async def delete_document(
    session: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID
) -> bool:
    result = await session.execute(
        delete(Document).where(Document.id == document_id, Document.user_id == user_id)
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]
