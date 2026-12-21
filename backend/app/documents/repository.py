"""Document queries. Every function takes a tenant session (RLS active) AND filters by
user_id explicitly: two independent layers, so a mistake in one doesn't leak data."""

import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, DocumentChunk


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
) -> tuple[list[Document], int]:
    total = await count_documents(session, user_id)
    rows = await session.scalars(
        select(Document)
        .where(Document.user_id == user_id)
        .order_by(Document.created_at.desc(), Document.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return list(rows), total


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
