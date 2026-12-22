import asyncio
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.main import create_app
from tests.auth.helpers import FakeGoogle, auth_settings, sign_in

CSRF = {"X-Requested-With": "fetch"}

ClientFactory = Callable[..., Any]


@pytest.fixture
def client_factory(
    tmp_path: Path, migrated_database_url: str, fake_google: FakeGoogle
) -> Iterator[ClientFactory]:
    """Open TestClients on apps with custom settings; all closed at teardown."""
    clients: list[TestClient] = []

    def make(*, generator: Any = None, chat_model: Any = None, **settings: Any) -> TestClient:
        app = create_app(
            auth_settings(tmp_path, migrated_database_url, **settings),
            google=fake_google,
            generator=generator,
            chat_model=chat_model,
        )
        test_client = TestClient(app, base_url="http://localhost:8000")
        test_client.__enter__()
        clients.append(test_client)
        return test_client

    yield make
    for test_client in clients:
        test_client.__exit__(None, None, None)


@pytest.fixture
def client(client_factory: ClientFactory) -> TestClient:
    result: TestClient = client_factory()
    return result


class Users:
    """Sign several Google users in on one TestClient and switch between them."""

    def __init__(self, client: TestClient, fake_google: FakeGoogle, key: rsa.RSAPrivateKey) -> None:
        self.client = client
        self.fake_google = fake_google
        self.key = key
        self.sessions: dict[str, str] = {}
        # Unique per instance: id(self) can repeat once an earlier instance is freed,
        # which would sign a later test into an earlier test's account.
        self.namespace = uuid.uuid4().hex

    def sign_in(self, name: str) -> None:
        self.client.cookies.clear()
        response = sign_in(
            self.client, self.fake_google, self.key, sub=f"sub-{name}-{self.namespace}", name=name
        )
        assert response.headers["location"] == "/"
        self.sessions[name] = self.client.cookies["session"]

    @contextmanager
    def acting_as(self, name: str) -> Iterator[TestClient]:
        if name not in self.sessions:
            self.sign_in(name)
        self.client.cookies.clear()
        self.client.cookies.set("session", self.sessions[name])
        yield self.client


@pytest.fixture
def users(client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey) -> Users:
    return Users(client, fake_google, signing_key)


def upload(client: TestClient, filename: str, data: bytes, content_type: str = "") -> Any:
    return client.post(
        "/api/documents",
        files={"file": (filename, data, content_type or "application/octet-stream")},
        headers=CSRF,
    )


def count_rows(database_url: str, query: str, *args: object) -> int:
    async def _count() -> int:
        connection = await asyncpg.connect(database_url)
        try:
            value = await connection.fetchval(query, *args)
            return int(value)
        finally:
            await connection.close()

    return asyncio.run(_count())
