"""The analysis worker against a real database (RLS active), with a fake model."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.analysis.llm import ModelError, TransientModelError
from app.analysis.worker import AnalysisWorker
from app.config import async_database_url
from app.db.models import Analysis, Document, User
from app.db.tenant import system_session, tenant_session
from app.documents import repository
from app.documents.chunking import chunk_text
from tests.analysis.fakes import FakeGenerator, scripted

Sessionmaker = async_sessionmaker[AsyncSession]


async def make_user(sessionmaker: Sessionmaker, name: str = "alice") -> uuid.UUID:
    async with system_session(sessionmaker) as session:
        user = User(google_sub=f"sub-{uuid.uuid4()}", email=f"{name}@example.com", name=name)
        session.add(user)
        await session.flush()
        return user.id


async def make_document(
    sessionmaker: Sessionmaker,
    user_id: uuid.UUID,
    text: str = "Hosting agreement. Uptime 99.9%.",
    *,
    status: str = "pending",
    attempts: int = 0,
) -> uuid.UUID:
    async with tenant_session(sessionmaker, user_id) as session:
        document = await repository.create_document(
            session,
            user_id=user_id,
            filename="contract.txt",
            mime_type="text/plain",
            size_bytes=len(text),
            text=text,
            failure=None,
            chunks=chunk_text(text),
        )
        await session.execute(
            update(Document)
            .where(Document.id == document.id)
            .values(status=status, attempts=attempts)
        )
        return document.id


@dataclass
class State:
    status: str
    error: str | None
    attempts: int
    analysis: Analysis | None


async def state(sessionmaker: Sessionmaker, user_id: uuid.UUID, document_id: uuid.UUID) -> State:
    async with tenant_session(sessionmaker, user_id) as session:
        document = await session.scalar(select(Document).where(Document.id == document_id))
        assert document is not None
        analysis = await session.scalar(select(Analysis).where(Analysis.document_id == document_id))
        return State(document.status, document.error, document.attempts, analysis)


def make_worker(
    sessionmaker: Sessionmaker, generator: FakeGenerator, text_budget: int = 10_000
) -> AnalysisWorker:
    return AnalysisWorker(
        sessionmaker,
        generator,
        concurrency=2,
        text_budget=text_budget,
        max_attempts=3,
        retry_delays=(0.0, 0.0),
    )


async def test_success_writes_analysis_and_marks_ready(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id)
    generator = FakeGenerator()

    await make_worker(sessionmaker, generator).process(user_id, document_id)

    result = await state(sessionmaker, user_id, document_id)
    assert (result.status, result.error, result.attempts) == ("ready", None, 1)
    assert result.analysis is not None
    assert result.analysis.user_id == user_id
    assert result.analysis.doc_type == "contract"
    assert result.analysis.tags == ["contract", "sla", "renewal"]
    assert result.analysis.model == "fake/test-model"
    assert "Hosting agreement" in generator.calls[0].prompt


async def test_long_document_is_read_in_chunk_order(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    text = "\n\n".join(f"Section {i} " + "word " * 400 for i in range(6))
    document_id = await make_document(sessionmaker, user_id, text)
    generator = FakeGenerator()

    await make_worker(sessionmaker, generator, text_budget=3_000).process(user_id, document_id)

    assert (await state(sessionmaker, user_id, document_id)).status == "ready"
    map_prompts = [c.prompt for c in generator.calls if "part of a longer" in c.instruction]
    assert len(map_prompts) > 1
    assert "Section 0" in map_prompts[0]
    assert "Section 5" in map_prompts[-1]


async def test_unusable_model_output_fails_with_reason(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id)

    await make_worker(sessionmaker, FakeGenerator(responder=scripted("nope"))).process(
        user_id, document_id
    )

    result = await state(sessionmaker, user_id, document_id)
    assert result.status == "failed"
    assert result.error == "The AI response couldn't be understood. Try re-analyzing."
    assert result.analysis is None


async def test_model_error_fails_without_leaking_details(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id)
    generator = FakeGenerator(responder=scripted(ModelError("AuthenticationError: key gsk_123")))

    await make_worker(sessionmaker, generator).process(user_id, document_id)

    result = await state(sessionmaker, user_id, document_id)
    assert result.status == "failed"
    assert result.error == "Analysis failed. Try re-analyzing."


async def test_rate_limit_after_retries_fails_as_busy(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id)
    generator = FakeGenerator(responder=scripted(TransientModelError("RateLimitError")))

    await make_worker(sessionmaker, generator).process(user_id, document_id)

    result = await state(sessionmaker, user_id, document_id)
    assert result.status == "failed"
    assert result.error is not None and "busy" in result.error
    assert len(generator.calls) == 3  # first try + two retries


async def test_unexpected_exception_fails_the_document(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id)

    await make_worker(
        sessionmaker, FakeGenerator(responder=scripted(RuntimeError("boom")))
    ).process(user_id, document_id)

    assert (await state(sessionmaker, user_id, document_id)).status == "failed"


async def test_document_deleted_mid_analysis_is_skipped(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id)

    class DeletingGenerator(FakeGenerator):
        async def generate(self, *, instruction: str, prompt: str) -> str:
            async with tenant_session(sessionmaker, user_id) as session:
                await repository.delete_document(session, user_id, document_id)
            return await super().generate(instruction=instruction, prompt=prompt)

    await make_worker(sessionmaker, DeletingGenerator()).process(user_id, document_id)

    async with tenant_session(sessionmaker, user_id) as session:
        assert await session.scalar(select(Analysis)) is None
        assert await session.scalar(select(Document)) is None


async def test_finished_documents_are_not_reprocessed(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    generator = FakeGenerator()
    worker = make_worker(sessionmaker, generator)

    for status in ("ready", "failed"):
        document_id = await make_document(sessionmaker, user_id, status=status)
        await worker.process(user_id, document_id)
        assert (await state(sessionmaker, user_id, document_id)).status == status

    assert generator.calls == []


async def test_attempt_cap_stops_crash_loops(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id, status="analyzing", attempts=3)
    generator = FakeGenerator()

    await make_worker(sessionmaker, generator).process(user_id, document_id)

    result = await state(sessionmaker, user_id, document_id)
    assert result.status == "failed"
    assert result.error is not None and "several tries" in result.error
    assert generator.calls == []


async def test_wrong_owner_cannot_process_a_document(sessionmaker: Sessionmaker) -> None:
    alice = await make_user(sessionmaker, "alice")
    bob = await make_user(sessionmaker, "bob")
    document_id = await make_document(sessionmaker, alice)
    generator = FakeGenerator()

    await make_worker(sessionmaker, generator).process(bob, document_id)

    assert generator.calls == []
    assert (await state(sessionmaker, alice, document_id)).status == "pending"


@pytest.fixture
async def fresh_sessionmaker(fresh_migrated_database_url: str) -> AsyncIterator[Sessionmaker]:
    engine = create_async_engine(
        async_database_url(fresh_migrated_database_url), poolclass=NullPool
    )
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_recovery_resumes_unfinished_documents_for_every_user(
    fresh_sessionmaker: Sessionmaker,
) -> None:
    sessionmaker = fresh_sessionmaker
    alice = await make_user(sessionmaker, "alice")
    bob = await make_user(sessionmaker, "bob")
    pending = await make_document(sessionmaker, alice)
    interrupted = await make_document(sessionmaker, bob, status="analyzing", attempts=1)
    done = await make_document(sessionmaker, alice, status="ready")
    generator = FakeGenerator()
    worker = make_worker(sessionmaker, generator)

    await worker.start()
    try:
        assert await worker.recover() == 2
        await worker.join()
    finally:
        await worker.stop()

    assert (await state(sessionmaker, alice, pending)).status == "ready"
    after = await state(sessionmaker, bob, interrupted)
    assert (after.status, after.attempts) == ("ready", 2)
    assert after.analysis is not None and after.analysis.user_id == bob
    assert (await state(sessionmaker, alice, done)).status == "ready"
    assert len(generator.calls) == 2


async def test_enqueue_ignores_duplicates(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id)
    generator = FakeGenerator()
    worker = make_worker(sessionmaker, generator)

    worker.enqueue(user_id, document_id)
    worker.enqueue(user_id, document_id)
    await worker.start()
    try:
        await worker.join()
    finally:
        await worker.stop()

    assert len(generator.calls) == 1
