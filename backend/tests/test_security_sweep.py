"""Checks that walk the app's real route table, so a route added later can't skip them."""

import uuid
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from tests.analysis.fakes import FakeGenerator
from tests.analysis.test_api import wait_until_finished
from tests.auth.helpers import FakeGoogle
from tests.chat.fakes import FakeChatModel
from tests.documents.helpers import CSRF, ClientFactory, Users, count_rows, upload

# Routes that are meant to work without a session.
PUBLIC_PREFIXES = ("/api/health", "/api/auth/")


@pytest.fixture
def sweep_users(
    client_factory: ClientFactory, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> Users:
    client = client_factory(generator=FakeGenerator(), chat_model=FakeChatModel())
    return Users(client, fake_google, signing_key)


def api_routes(client: TestClient) -> list[tuple[str, str]]:
    """Every (method, path) the app serves under /api, read from its generated OpenAPI schema
    (which comes from the real route table, including nested routers)."""
    schema = client.app.openapi()  # type: ignore[attr-defined]
    return [
        (method.upper(), path)
        for path, operations in sorted(schema["paths"].items())
        if path.startswith("/api")
        for method in sorted(operations)
        if method.upper() not in {"HEAD", "OPTIONS"}
    ]


def fill(path: str, document_id: str) -> str:
    return path.replace("{document_id}", document_id)


def call(client: TestClient, method: str, path: str) -> Any:
    kwargs: dict[str, Any] = {"headers": CSRF}
    if method == "POST" and path.endswith("/chat"):
        kwargs["json"] = {"message": "hello"}
    if method == "POST" and path == "/api/documents":
        kwargs["files"] = {"file": ("a.txt", b"text", "text/plain")}
    return client.request(method, path, **kwargs)


def test_every_api_route_requires_sign_in(sweep_users: Users) -> None:
    client = sweep_users.client
    client.cookies.clear()
    checked = []
    for method, path in api_routes(client):
        if path.startswith(PUBLIC_PREFIXES):
            continue
        response = call(client, method, fill(path, str(uuid.uuid4())))
        assert response.status_code == 401, f"{method} {path} answered {response.status_code}"
        checked.append((method, path))

    assert len(checked) >= 12  # guards against the walk silently finding nothing


def test_foreign_ids_look_exactly_like_missing_ones(sweep_users: Users) -> None:
    with sweep_users.acting_as("alice") as client:
        alice_document = upload(client, "alice.txt", b"Alice private notes.").json()["id"]
        wait_until_finished(client, alice_document)
        client.post(f"/api/documents/{alice_document}/chat", json={"message": "hi"}, headers=CSRF)

    per_document = [(m, p) for m, p in api_routes(sweep_users.client) if "{document_id}" in p]
    assert len(per_document) >= 7
    with sweep_users.acting_as("bob") as client:
        for method, path in per_document:
            foreign = call(client, method, fill(path, alice_document))
            missing = call(client, method, fill(path, str(uuid.uuid4())))
            assert foreign.status_code == 404, f"{method} {path} answered {foreign.status_code}"
            assert (foreign.status_code, foreign.content) == (missing.status_code, missing.content)

    with sweep_users.acting_as("alice") as client:
        assert client.get(f"/api/documents/{alice_document}").status_code == 200
        assert len(client.get(f"/api/documents/{alice_document}/chat").json()["messages"]) == 2


ATTACHED_ROWS = {
    "documents": "SELECT count(*) FROM documents WHERE id = $1",
    "document_chunks": "SELECT count(*) FROM document_chunks WHERE document_id = $1",
    "analyses": "SELECT count(*) FROM analyses WHERE document_id = $1",
    "chat_messages": "SELECT count(*) FROM chat_messages WHERE document_id = $1",
}


def test_deleting_a_document_removes_everything_attached_to_it(
    sweep_users: Users, migrated_database_url: str
) -> None:
    def rows(document_id: str) -> dict[str, int]:
        return {
            table: count_rows(migrated_database_url, query, uuid.UUID(document_id))
            for table, query in ATTACHED_ROWS.items()
        }

    with sweep_users.acting_as("alice") as client:
        document_id = upload(client, "gone.txt", b"Some text to remove.").json()["id"]
        wait_until_finished(client, document_id)
        client.post(f"/api/documents/{document_id}/chat", json={"message": "hi"}, headers=CSRF)
        before = rows(document_id)
        assert client.delete(f"/api/documents/{document_id}", headers=CSRF).status_code == 204

    assert before == {"documents": 1, "document_chunks": 1, "analyses": 1, "chat_messages": 2}
    assert rows(document_id) == dict.fromkeys(ATTACHED_ROWS, 0)
