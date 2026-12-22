import logging
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator

from app.auth.deps import CurrentUserDep
from app.chat import repository
from app.chat.service import ChatError, ChatService
from app.db.models import ChatMessage
from app.db.tenant import tenant_session
from app.documents import repository as documents
from app.documents.routes import NOT_FOUND, database
from app.ratelimit import rate_limited

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_MESSAGE_CHARS = 2000


class ChatMessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    created_at: datetime

    @classmethod
    def build(cls, message: ChatMessage) -> "ChatMessageOut":
        return cls(
            id=message.id, role=message.role, content=message.content, created_at=message.created_at
        )


class ChatHistory(BaseModel):
    messages: list[ChatMessageOut]


class ChatRequest(BaseModel):
    message: str = Field(max_length=MAX_MESSAGE_CHARS)

    @field_validator("message")
    @classmethod
    def not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Write a message first.")
        return value


class ChatReply(BaseModel):
    question: ChatMessageOut
    answer: ChatMessageOut


class RecentChatOut(BaseModel):
    document_id: uuid.UUID
    filename: str
    last_chat_at: datetime
    chat_message_count: int
    last_question: str


class RecentChats(BaseModel):
    chats: list[RecentChatOut]


@router.get("/documents/{document_id}/chat")
async def get_chat(request: Request, user: CurrentUserDep, document_id: uuid.UUID) -> ChatHistory:
    async with tenant_session(database(request), user.id) as session:
        if await documents.get_document_with_analysis(session, user.id, document_id) is None:
            raise NOT_FOUND
        messages = await repository.history(session, user.id, document_id)
        return ChatHistory(messages=[ChatMessageOut.build(m) for m in messages])


@router.post("/documents/{document_id}/chat", dependencies=[Depends(rate_limited("chat"))])
async def send_chat(
    request: Request, user: CurrentUserDep, document_id: uuid.UUID, body: ChatRequest
) -> ChatReply:
    database(request)
    chat: ChatService | None = request.app.state.chat
    if chat is None:
        # Still 404 for documents that aren't the user's, so this reveals nothing.
        async with tenant_session(database(request), user.id) as session:
            if await documents.get_document_with_analysis(session, user.id, document_id) is None:
                raise NOT_FOUND
        raise HTTPException(status_code=503, detail="AI chat isn't configured.")
    try:
        exchange = await chat.ask(user.id, document_id, body.message)
    except ChatError as error:
        raise HTTPException(status_code=error.status_code, detail=error.message) from None
    return ChatReply(
        question=ChatMessageOut.build(exchange.question),
        answer=ChatMessageOut.build(exchange.answer),
    )


@router.delete("/documents/{document_id}/chat", status_code=204)
async def clear_chat(request: Request, user: CurrentUserDep, document_id: uuid.UUID) -> Response:
    async with tenant_session(database(request), user.id) as session:
        if await documents.get_document_with_analysis(session, user.id, document_id) is None:
            raise NOT_FOUND
        await repository.clear(session, user.id, document_id)
    logger.info("User %s cleared the chat on document %s", user.id, document_id)
    return Response(status_code=204)


@router.get("/chats/recent")
async def get_recent_chats(
    request: Request, user: CurrentUserDep, limit: Annotated[int, Query(ge=1, le=20)] = 5
) -> RecentChats:
    async with tenant_session(database(request), user.id) as session:
        recent = await repository.recent_chats(session, user.id, limit)
    return RecentChats(
        chats=[
            RecentChatOut(
                document_id=r.document_id,
                filename=r.filename,
                last_chat_at=r.last_chat_at,
                chat_message_count=r.chat_message_count,
                last_question=r.last_question,
            )
            for r in recent
        ]
    )
