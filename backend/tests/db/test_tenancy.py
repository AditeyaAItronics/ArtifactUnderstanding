"""Tenant isolation at the database layer.

These tests issue deliberately *unscoped* queries (no WHERE user_id = ...) inside a
tenant transaction. Row-Level Security must still return only the tenant's rows.
"""

import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.config import async_database_url
from app.db.models import Analysis, ChatMessage, Document, DocumentChunk, User
from app.db.tenant import system_session, tenant_session

Sessionmaker = async_sessionmaker  # type: ignore[type-arg]


@dataclass
class Tenant:
    user_id: uuid.UUID
    document_id: uuid.UUID


async def make_tenant(sessionmaker: Sessionmaker, name: str) -> Tenant:
    """Create a user (system session) and one document with children (tenant session)."""
    async with system_session(sessionmaker) as session:
        user = User(google_sub=f"sub-{uuid.uuid4()}", email=f"{name}@example.com", name=name)
        session.add(user)
        await session.flush()
        user_id = user.id

    async with tenant_session(sessionmaker, user_id) as session:
        document = Document(
            user_id=user_id,
            filename=f"{name}-contract.pdf",
            mime_type="application/pdf",
            size_bytes=1234,
            char_count=11,
            text=f"{name} secret",
        )
        session.add(document)
        await session.flush()
        session.add_all(
            [
                Analysis(
                    document_id=document.id,
                    user_id=user_id,
                    summary=f"{name} summary",
                    key_points=["one"],
                    tags=["contract"],
                    doc_type="contract",
                    model="test",
                ),
                DocumentChunk(
                    document_id=document.id, user_id=user_id, ordinal=0, content=f"{name} chunk"
                ),
                ChatMessage(document_id=document.id, user_id=user_id, role="user", content="hi"),
            ]
        )
        document_id = document.id
    return Tenant(user_id=user_id, document_id=document_id)


@pytest.fixture
async def alice(sessionmaker: Sessionmaker) -> Tenant:
    return await make_tenant(sessionmaker, "alice")


@pytest.fixture
async def bob(sessionmaker: Sessionmaker) -> Tenant:
    return await make_tenant(sessionmaker, "bob")


@pytest.mark.parametrize("model", [Document, Analysis, DocumentChunk, ChatMessage])
async def test_unscoped_select_returns_only_own_rows(
    sessionmaker: Sessionmaker, alice: Tenant, bob: Tenant, model: type
) -> None:
    async with tenant_session(sessionmaker, bob.user_id) as session:
        owners = set((await session.scalars(select(model.user_id))).all())  # type: ignore[attr-defined]

    assert owners == {bob.user_id}


async def test_get_by_id_of_other_users_document_finds_nothing(
    sessionmaker: Sessionmaker, alice: Tenant, bob: Tenant
) -> None:
    async with tenant_session(sessionmaker, bob.user_id) as session:
        found = await session.get(Document, alice.document_id)

    assert found is None


async def test_cannot_insert_row_owned_by_another_user(
    sessionmaker: Sessionmaker, alice: Tenant, bob: Tenant
) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_session(sessionmaker, bob.user_id) as session:
            session.add(
                Document(
                    user_id=alice.user_id,
                    filename="planted.txt",
                    mime_type="text/plain",
                    size_bytes=1,
                    char_count=1,
                    text="x",
                )
            )


async def test_cannot_attach_child_row_to_another_users_document(
    sessionmaker: Sessionmaker, alice: Tenant, bob: Tenant
) -> None:
    # user_id passes RLS (it is bob's), but the document belongs to alice.
    with pytest.raises(DBAPIError):
        async with tenant_session(sessionmaker, bob.user_id) as session:
            session.add(
                ChatMessage(
                    document_id=alice.document_id, user_id=bob.user_id, role="user", content="x"
                )
            )


async def test_update_and_delete_of_other_users_rows_affect_nothing(
    sessionmaker: Sessionmaker, alice: Tenant, bob: Tenant
) -> None:
    async with tenant_session(sessionmaker, bob.user_id) as session:
        updated = await session.execute(
            update(Document).where(Document.id == alice.document_id).values(filename="pwned")
        )
        deleted = await session.execute(delete(Document).where(Document.id == alice.document_id))

    assert updated.rowcount == 0  # type: ignore[attr-defined]
    assert deleted.rowcount == 0  # type: ignore[attr-defined]
    async with tenant_session(sessionmaker, alice.user_id) as session:
        document = await session.get(Document, alice.document_id)
    assert document is not None
    assert document.filename == "alice-contract.pdf"


async def test_cannot_hand_own_row_to_another_user(
    sessionmaker: Sessionmaker, alice: Tenant, bob: Tenant
) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_session(sessionmaker, bob.user_id) as session:
            await session.execute(
                update(Document).where(Document.id == bob.document_id).values(user_id=alice.user_id)
            )


async def test_missing_tenant_context_fails_closed(
    sessionmaker: Sessionmaker, alice: Tenant
) -> None:
    with pytest.raises(DBAPIError):
        async with sessionmaker() as session, session.begin():
            await session.execute(text("SET LOCAL ROLE app_tenant"))
            await session.execute(select(Document))


async def test_tenant_role_cannot_read_users_table(
    sessionmaker: Sessionmaker, alice: Tenant, bob: Tenant
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with tenant_session(sessionmaker, bob.user_id) as session:
            await session.execute(select(User))


async def test_tenant_context_does_not_leak_to_next_transaction_on_same_connection(
    migrated_database_url: str, alice: Tenant
) -> None:
    # One pooled connection, reused: the second transaction must not inherit alice's context.
    engine: AsyncEngine = create_async_engine(
        async_database_url(migrated_database_url), pool_size=1, max_overflow=0
    )
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with tenant_session(sessionmaker, alice.user_id) as session:
            assert await session.scalar(select(func.count()).select_from(Document)) == 1

        async with sessionmaker() as session:
            role = await session.scalar(text("SELECT current_user"))
            assert role != "app_tenant"

        with pytest.raises(DBAPIError):
            async with sessionmaker() as session, session.begin():
                await session.execute(text("SET LOCAL ROLE app_tenant"))
                await session.execute(select(Document))
    finally:
        await engine.dispose()


async def test_deleting_document_cascades_to_children(
    sessionmaker: Sessionmaker, alice: Tenant
) -> None:
    async with tenant_session(sessionmaker, alice.user_id) as session:
        await session.execute(delete(Document).where(Document.id == alice.document_id))

    async with tenant_session(sessionmaker, alice.user_id) as session:
        for model in (Analysis, DocumentChunk, ChatMessage):
            count = await session.scalar(select(func.count()).select_from(model))
            assert count == 0, model.__name__


async def test_system_session_sees_all_tenants(
    sessionmaker: Sessionmaker, alice: Tenant, bob: Tenant
) -> None:
    # Used only by auth and the startup recovery job, never by request handlers.
    async with system_session(sessionmaker) as session:
        owners = set((await session.scalars(select(Document.user_id))).all())

    assert {alice.user_id, bob.user_id} <= owners
