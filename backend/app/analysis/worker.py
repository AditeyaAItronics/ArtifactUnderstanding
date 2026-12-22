"""In-process background analysis.

A small pool of asyncio tasks takes (user_id, document_id) jobs from a queue. Each job:

1. claims the document in a tenant transaction (pending/analyzing -> analyzing, attempts+1);
2. calls the model with no transaction open (calls can take minutes);
3. writes the result in a second tenant transaction, but only if the document still
   exists and is still `analyzing` (it may have been deleted meanwhile).

Every database step runs as the document's owner with RLS active. Only startup recovery
uses the owner role, to find unfinished documents across all users.

On restart, documents left `pending` or `analyzing` are queued again; `attempts` stops a
document that crashes the process from looping forever. Single instance only: two
replicas would each run their own queue.
"""

import asyncio
import logging
import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analysis.analyzer import AnalysisError, AnalysisResult, analyze
from app.analysis.llm import TextGenerator, TransientModelError
from app.db.models import Analysis, Document, DocumentChunk
from app.db.tenant import system_session, tenant_session
from app.waits import describe_wait

logger = logging.getLogger(__name__)

IN_PROGRESS = ("pending", "analyzing")
BUSY_MESSAGE = "The AI service is busy right now. Try re-analyzing in a few minutes."
FAILED_MESSAGE = "Analysis failed. Try re-analyzing."
TOO_MANY_TRIES_MESSAGE = "Analysis didn't finish after several tries. Try re-analyzing."

Job = tuple[uuid.UUID, uuid.UUID]


def busy_message(error: TransientModelError) -> str:
    if not error.daily:
        return BUSY_MESSAGE
    when = f"in about {describe_wait(error.retry_after)}" if error.retry_after else "later"
    return f"The AI service's daily limit has been reached. Try re-analyzing {when}."


class AnalysisWorker:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        generator: TextGenerator,
        *,
        concurrency: int,
        text_budget: int,
        max_attempts: int,
        retry_delays: Sequence[float] = (5.0, 20.0, 60.0),
    ) -> None:
        self._sessionmaker = sessionmaker
        self._generator = generator
        self._concurrency = concurrency
        self._text_budget = text_budget
        self._max_attempts = max_attempts
        self._retry_delays = tuple(retry_delays)
        self._queue: asyncio.Queue[Job] = asyncio.Queue()
        self._queued: set[uuid.UUID] = set()
        self._tasks: list[asyncio.Task[None]] = []

    # --- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._run(), name=f"analysis-worker-{n}")
            for n in range(self._concurrency)
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def join(self) -> None:
        """Wait until every queued job has finished."""
        await self._queue.join()

    def enqueue(self, user_id: uuid.UUID, document_id: uuid.UUID) -> None:
        if document_id in self._queued:
            return
        self._queued.add(document_id)
        self._queue.put_nowait((user_id, document_id))

    async def recover(self) -> int:
        """Queue every document a previous process left unfinished, oldest first."""
        async with system_session(self._sessionmaker) as session:
            rows = (
                await session.execute(
                    select(Document.user_id, Document.id)
                    .where(Document.status.in_(IN_PROGRESS))
                    .order_by(Document.created_at, Document.id)
                )
            ).all()
        for user_id, document_id in rows:
            self.enqueue(user_id, document_id)
        if rows:
            logger.info("Queued %d unfinished document(s) for analysis", len(rows))
        return len(rows)

    async def _run(self) -> None:
        while True:
            user_id, document_id = await self._queue.get()
            try:
                await self.process(user_id, document_id)
            except Exception:
                logger.exception("Analysis job crashed for document %s", document_id)
            finally:
                self._queued.discard(document_id)
                self._queue.task_done()

    # --- one job -------------------------------------------------------------

    async def process(self, user_id: uuid.UUID, document_id: uuid.UUID) -> None:
        claimed = await self._claim(user_id, document_id)
        if claimed is None:
            return
        text, chunks = claimed

        try:
            result = await analyze(
                text,
                chunks,
                self._generator,
                text_budget=self._text_budget,
                retry_delays=self._retry_delays,
            )
        except AnalysisError as error:
            logger.warning("Analysis output unusable for document %s", document_id)
            await self._fail(user_id, document_id, str(error))
        except TransientModelError as error:
            logger.warning("AI service busy for document %s: %s", document_id, error)
            await self._fail(user_id, document_id, busy_message(error))
        except asyncio.CancelledError:
            raise  # Shutting down: left `analyzing`, recovered on next start.
        except Exception as error:
            # Log the type only: provider messages can echo request details.
            logger.error("Analysis failed for document %s: %s", document_id, type(error).__name__)
            await self._fail(user_id, document_id, FAILED_MESSAGE)
        else:
            await self._save(user_id, document_id, result)

    async def _locked(
        self, session: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID
    ) -> Document | None:
        document: Document | None = await session.scalar(
            select(Document)
            .where(Document.id == document_id, Document.user_id == user_id)
            .with_for_update()
        )
        return document

    async def _claim(
        self, user_id: uuid.UUID, document_id: uuid.UUID
    ) -> tuple[str, list[str]] | None:
        async with tenant_session(self._sessionmaker, user_id) as session:
            document = await self._locked(session, user_id, document_id)
            if document is None or document.status not in IN_PROGRESS:
                return None
            if document.attempts >= self._max_attempts:
                document.status = "failed"
                document.error = TOO_MANY_TRIES_MESSAGE
                logger.warning("Document %s hit the analysis attempt limit", document_id)
                return None
            document.status = "analyzing"
            document.attempts += 1
            document.error = None
            chunks = await session.scalars(
                select(DocumentChunk.content)
                .where(DocumentChunk.document_id == document_id, DocumentChunk.user_id == user_id)
                .order_by(DocumentChunk.ordinal)
            )
            return document.text, list(chunks)

    async def _save(
        self, user_id: uuid.UUID, document_id: uuid.UUID, result: AnalysisResult
    ) -> None:
        async with tenant_session(self._sessionmaker, user_id) as session:
            document = await self._locked(session, user_id, document_id)
            if document is None or document.status != "analyzing":
                return  # Deleted (or reset) while the model was working.
            values = {
                "summary": result.summary,
                "key_points": result.key_points,
                "tags": result.tags,
                "doc_type": result.doc_type,
                "model": self._generator.model_name,
            }
            await session.execute(
                insert(Analysis)
                .values(document_id=document_id, user_id=user_id, **values)
                .on_conflict_do_update(index_elements=[Analysis.document_id], set_=values)
            )
            document.status = "ready"
            document.error = None
        logger.info("Analyzed document %s", document_id)

    async def _fail(self, user_id: uuid.UUID, document_id: uuid.UUID, message: str) -> None:
        async with tenant_session(self._sessionmaker, user_id) as session:
            document = await self._locked(session, user_id, document_id)
            if document is None or document.status != "analyzing":
                return
            document.status = "failed"
            document.error = message
