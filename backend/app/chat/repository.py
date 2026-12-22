"""Chat history queries. Tenant session (RLS) plus explicit user_id filters, as elsewhere."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Select, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChatMessage, Document

PREVIEW_CHARS = 120


async def history(
    session: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID, limit: int | None = None
) -> list[ChatMessage]:
    """The conversation oldest first; with `limit`, only its last `limit` messages."""
    query = (
        select(ChatMessage)
        .where(ChatMessage.document_id == document_id, ChatMessage.user_id == user_id)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.role.desc())
    )
    if limit is not None:
        query = query.limit(limit)
    return list(reversed(list(await session.scalars(query))))


async def add_exchange(
    session: AsyncSession,
    user_id: uuid.UUID,
    document_id: uuid.UUID,
    *,
    question: str,
    asked_at: datetime,
    answer: str,
    answered_at: datetime,
) -> tuple[ChatMessage, ChatMessage]:
    asked = ChatMessage(
        document_id=document_id, user_id=user_id, role="user", content=question, created_at=asked_at
    )
    answered = ChatMessage(
        document_id=document_id,
        user_id=user_id,
        role="assistant",
        content=answer,
        created_at=answered_at,
    )
    session.add_all([asked, answered])
    await session.flush()
    return asked, answered


async def clear(session: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID) -> None:
    await session.execute(
        delete(ChatMessage).where(
            ChatMessage.document_id == document_id, ChatMessage.user_id == user_id
        )
    )


def activity(user_id: uuid.UUID) -> Select[uuid.UUID, int, datetime]:
    """Per document: message count and time of the last message (for joining onto lists)."""
    return (
        select(
            ChatMessage.document_id,
            func.count().label("message_count"),
            func.max(ChatMessage.created_at).label("last_chat_at"),
        )
        .where(ChatMessage.user_id == user_id)
        .group_by(ChatMessage.document_id)
    )


@dataclass(frozen=True)
class RecentChat:
    document_id: uuid.UUID
    filename: str
    last_chat_at: datetime
    chat_message_count: int
    last_question: str


async def recent_chats(session: AsyncSession, user_id: uuid.UUID, limit: int) -> list[RecentChat]:
    stats = activity(user_id).subquery()
    last_question = (
        select(func.left(ChatMessage.content, PREVIEW_CHARS))
        .where(
            ChatMessage.document_id == stats.c.document_id,
            ChatMessage.user_id == user_id,
            ChatMessage.role == "user",
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    rows = await session.execute(
        select(
            Document.id,
            Document.filename,
            stats.c.last_chat_at,
            stats.c.message_count,
            last_question,
        )
        .join(stats, stats.c.document_id == Document.id)
        .where(Document.user_id == user_id)
        .order_by(stats.c.last_chat_at.desc(), Document.id)
        .limit(limit)
    )
    return [
        RecentChat(document_id, filename, last_at, int(count), question or "")
        for document_id, filename, last_at, count, question in rows.tuples()
    ]
