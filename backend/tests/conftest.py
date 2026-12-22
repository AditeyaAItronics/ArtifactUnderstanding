"""Shared fixtures.

Database tests use TEST_DATABASE_URL when set (CI: a Postgres service container).
Otherwise they start a throwaway local Postgres with `pgserver` (dev dependency),
so no Docker is needed on a developer machine.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import async_database_url

BACKEND_DIR = Path(__file__).resolve().parent.parent

# Shared auth fixtures (signing keys, FakeGoogle, signed-in client) for every test package.
pytest_plugins = ["tests.auth.helpers", "tests.documents.helpers"]


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never reach a real AI provider, even when the shell has a key set.

    Also marks the environment as "test", so the app leaves logging alone."""
    monkeypatch.setenv("APP_ENV", "test")
    for name in list(os.environ):
        if name.startswith("GROQ_"):
            monkeypatch.delenv(name)


@pytest.fixture(scope="session")
def postgres_server_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        yield url
        return
    import pgserver  # type: ignore[import-untyped]

    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="stop")
    try:
        yield server.get_uri()
    finally:
        server.cleanup()


def create_database(server_url: str) -> str:
    """Create a uniquely named empty database and return its URL."""
    name = f"test_{uuid.uuid4().hex[:12]}"

    async def _create() -> None:
        connection = await asyncpg.connect(server_url)
        try:
            await connection.execute(f'CREATE DATABASE "{name}"')
        finally:
            await connection.close()

    asyncio.run(_create())
    return make_url(server_url).set(database=name).render_as_string(hide_password=False)


def alembic_config(database_url: str) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


@pytest.fixture
def empty_database_url(postgres_server_url: str) -> str:
    return create_database(postgres_server_url)


@pytest.fixture(scope="session")
def migrated_database_url(postgres_server_url: str) -> str:
    url = create_database(postgres_server_url)
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
def fresh_migrated_database_url(postgres_server_url: str) -> str:
    """A migrated database of its own, for tests that look at every row in a table."""
    url = create_database(postgres_server_url)
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
async def engine(migrated_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(async_database_url(migrated_database_url), poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
def sessionmaker(engine: AsyncEngine) -> async_sessionmaker:  # type: ignore[type-arg]
    return async_sessionmaker(engine, expire_on_commit=False)
