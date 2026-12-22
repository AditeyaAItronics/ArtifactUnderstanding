"""One chat turn: load the document and recent history, ask the model, store the exchange.

The model call happens with no transaction open. The question is stored only together
with a successful answer, so a failed turn leaves no half-conversation behind; the
browser keeps the unsent text so the user can retry.
"""

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import defer

from app.analysis.llm import ChatModel, Tool, TransientModelError, Turn
from app.chat import repository
from app.chat.agent import build_instruction, make_search_tool
from app.db.models import Analysis, ChatMessage, Document
from app.db.tenant import tenant_session
from app.waits import describe_wait

logger = logging.getLogger(__name__)

MAX_ANSWER_CHARS = 20_000
# A user is waiting, so only short provider waits are worth sitting through.
MAX_CHAT_WAIT_SECONDS = 10.0


class ChatError(Exception):
    status_code = 500
    message = "Something went wrong."

    def __init__(self, message: str | None = None) -> None:
        self.message = message or type(self).message
        super().__init__(self.message)


class DocumentNotFound(ChatError):
    status_code = 404
    message = "Document not found"


class NothingToDiscuss(ChatError):
    status_code = 409
    message = "This document has no text to chat about."


class ChatBusy(ChatError):
    status_code = 503
    message = "The AI service is busy. Try again in a moment."


class ChatFailed(ChatError):
    status_code = 502
    message = "The AI couldn't answer. Try again."


def busy_text(error: TransientModelError) -> str | None:
    """What to tell the user; None keeps the default message."""
    if error.daily:
        when = f"in about {describe_wait(error.retry_after)}" if error.retry_after else "later"
        return f"The AI service's daily limit has been reached. Try again {when}."
    if error.retry_after is not None:
        return f"The AI service is busy. Try again in {describe_wait(error.retry_after)}."
    return None


@dataclass(frozen=True)
class Exchange:
    question: ChatMessage
    answer: ChatMessage


class ChatService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        model: ChatModel,
        *,
        text_budget: int,
        history_limit: int,
        retry_delays: Sequence[float] = (3.0, 8.0),
    ) -> None:
        self._sessionmaker = sessionmaker
        self._model = model
        self._text_budget = text_budget
        self._history_limit = history_limit
        self._retry_delays = tuple(retry_delays)

    async def ask(self, user_id: uuid.UUID, document_id: uuid.UUID, question: str) -> Exchange:
        asked_at = datetime.now(UTC)
        async with tenant_session(self._sessionmaker, user_id) as session:
            document = await session.scalar(
                select(Document)
                .where(Document.id == document_id, Document.user_id == user_id)
                .options(defer(Document.text))
            )
            if document is None:
                raise DocumentNotFound()
            if document.char_count == 0:
                raise NothingToDiscuss()
            fits = document.char_count <= self._text_budget
            text = None
            summary = None
            if fits:
                text = await session.scalar(
                    select(Document.text).where(
                        Document.id == document_id, Document.user_id == user_id
                    )
                )
            else:
                summary = await session.scalar(
                    select(Analysis.summary).where(
                        Analysis.document_id == document_id, Analysis.user_id == user_id
                    )
                )
            past = await repository.history(session, user_id, document_id, self._history_limit)
            history: list[Turn] = [
                ("user" if m.role == "user" else "assistant", m.content) for m in past
            ]

        tools: list[Tool] = (
            [] if fits else [make_search_tool(self._sessionmaker, user_id, document_id)]
        )
        answer = await self._converse(
            build_instruction(text, summary), history, question, tools, document_id
        )

        async with tenant_session(self._sessionmaker, user_id) as session:
            still_there = await session.scalar(
                select(Document.id)
                .where(Document.id == document_id, Document.user_id == user_id)
                .with_for_update()
            )
            if still_there is None:
                raise DocumentNotFound()  # Deleted while the model was answering.
            asked, answered = await repository.add_exchange(
                session,
                user_id,
                document_id,
                question=question,
                asked_at=asked_at,
                answer=answer.strip()[:MAX_ANSWER_CHARS],
                answered_at=max(datetime.now(UTC), asked_at),
            )
        return Exchange(asked, answered)

    async def _converse(
        self,
        instruction: str,
        history: list[Turn],
        question: str,
        tools: list[Tool],
        document_id: uuid.UUID,
    ) -> str:
        delays = list(self._retry_delays)
        while True:
            try:
                return await self._model.converse(
                    instruction=instruction, history=history, message=question, tools=tools
                )
            except TransientModelError as error:
                short = error.retry_after is None or error.retry_after <= MAX_CHAT_WAIT_SECONDS
                if delays and not error.daily and short:
                    wait = delays.pop(0)
                    if error.retry_after is not None:
                        wait = max(wait, error.retry_after + 0.5)
                    await asyncio.sleep(wait)
                    continue
                logger.warning("AI service busy during chat on %s: %s", document_id, error)
                raise ChatBusy(busy_text(error)) from None
            except Exception as error:
                # Log the type only: provider messages can echo request details.
                logger.error("Chat failed on %s: %s", document_id, type(error).__name__)
                raise ChatFailed() from None
