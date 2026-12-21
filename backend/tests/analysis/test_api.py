"""Analysis through the HTTP API: upload -> ready, analysis in responses, re-analyze."""

import json
import time
import uuid
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.db.tenant import tenant_session
from app.documents import repository
from tests.analysis.fakes import VALID_ANALYSIS, FakeGenerator, scripted
from tests.analysis.test_worker import Sessionmaker, make_document, make_user
from tests.auth.helpers import FakeGoogle
from tests.documents.helpers import CSRF, ClientFactory, Users, count_rows, upload
from tests.documents.samples import make_blank_pdf

FINISHED = {"ready", "failed"}


def wait_until_finished(client: TestClient, document_id: str, timeout: float = 15) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        body = client.get(f"/api/documents/{document_id}").json()
        if body["status"] in FINISHED or time.monotonic() > deadline:
            return body
        time.sleep(0.05)


@pytest.fixture
def generator() -> FakeGenerator:
    return FakeGenerator()


@pytest.fixture
def analyzing_users(
    client_factory: ClientFactory,
    fake_google: FakeGoogle,
    signing_key: rsa.RSAPrivateKey,
    generator: FakeGenerator,
) -> Users:
    return Users(client_factory(generator=generator), fake_google, signing_key)


def test_upload_is_analyzed_and_shown(analyzing_users: Users) -> None:
    with analyzing_users.acting_as("alice") as client:
        created = upload(client, "contract.txt", b"Hosting agreement. Uptime 99.9%.").json()
        assert created["status"] == "pending"
        assert created["tags"] == [] and created["doc_type"] is None

        detail = wait_until_finished(client, created["id"])
        listed = client.get("/api/documents").json()["items"][0]

    assert detail["status"] == "ready"
    assert detail["analysis"]["summary"] == VALID_ANALYSIS["summary"]
    assert detail["analysis"]["key_points"] == VALID_ANALYSIS["key_points"]
    assert detail["analysis"]["model"] == "fake/test-model"
    assert listed["tags"] == ["contract", "sla", "renewal"]
    assert listed["doc_type"] == "contract"
    assert "text" not in listed


def test_failed_extraction_is_never_sent_to_the_model(
    analyzing_users: Users, generator: FakeGenerator
) -> None:
    with analyzing_users.acting_as("alice") as client:
        created = upload(client, "scan.pdf", make_blank_pdf()).json()
        response = client.post(f"/api/documents/{created['id']}/reanalyze", headers=CSRF)

    assert created["status"] == "failed"
    assert response.status_code == 409
    assert response.json()["detail"] == "This document has no text to analyze."
    assert generator.calls == []


def test_reanalyze_replaces_the_analysis(analyzing_users: Users, generator: FakeGenerator) -> None:
    second = {**VALID_ANALYSIS, "summary": "Second opinion.", "tags": ["hosting"]}
    generator.responder = scripted(json.dumps(VALID_ANALYSIS), json.dumps(second))

    with analyzing_users.acting_as("alice") as client:
        document_id = upload(client, "contract.txt", b"Hosting agreement.").json()["id"]
        assert wait_until_finished(client, document_id)["status"] == "ready"

        response = client.post(f"/api/documents/{document_id}/reanalyze", headers=CSRF)
        assert response.status_code == 202
        assert response.json()["status"] == "pending"
        assert response.json()["analysis"] is None
        detail = wait_until_finished(client, document_id)

    assert detail["status"] == "ready"
    assert detail["analysis"]["summary"] == "Second opinion."
    assert detail["tags"] == ["hosting"]


def test_reanalyze_recovers_a_failed_analysis(
    analyzing_users: Users, generator: FakeGenerator
) -> None:
    generator.responder = scripted("bad", "still bad", json.dumps(VALID_ANALYSIS))

    with analyzing_users.acting_as("alice") as client:
        document_id = upload(client, "contract.txt", b"Hosting agreement.").json()["id"]
        failed = wait_until_finished(client, document_id)
        client.post(f"/api/documents/{document_id}/reanalyze", headers=CSRF)
        recovered = wait_until_finished(client, document_id)

    assert failed["status"] == "failed"
    assert failed["error"] == "The AI response couldn't be understood. Try re-analyzing."
    assert recovered["status"] == "ready"
    assert recovered["error"] is None


def test_without_a_model_documents_wait_and_reanalyze_is_503(users: Users) -> None:
    with users.acting_as("alice") as client:
        document_id = upload(client, "notes.md", b"# Notes").json()["id"]
        time.sleep(0.2)
        detail = client.get(f"/api/documents/{document_id}").json()
        response = client.post(f"/api/documents/{document_id}/reanalyze", headers=CSRF)

    assert detail["status"] == "pending"
    assert detail["analysis"] is None
    assert response.status_code == 503
    assert response.json()["detail"] == "AI analysis isn't configured."


def test_reanalyze_unknown_document_is_404(analyzing_users: Users) -> None:
    with analyzing_users.acting_as("alice") as client:
        response = client.post(f"/api/documents/{uuid.uuid4()}/reanalyze", headers=CSRF)

    assert response.status_code == 404


async def test_reset_refuses_documents_still_in_progress(sessionmaker: Sessionmaker) -> None:
    user_id = await make_user(sessionmaker)
    for status in ("pending", "analyzing"):
        document_id = await make_document(sessionmaker, user_id, status=status)
        async with tenant_session(sessionmaker, user_id) as session:
            outcome = await repository.reset_for_analysis(session, user_id, document_id)
        assert outcome == "busy"


# --- isolation ---------------------------------------------------------------


def test_other_user_cannot_see_or_reanalyze_an_analysis(
    analyzing_users: Users, generator: FakeGenerator, migrated_database_url: str
) -> None:
    with analyzing_users.acting_as("alice") as client:
        alice_id = upload(client, "alice.txt", b"Alice's private contract.").json()["id"]
        assert wait_until_finished(client, alice_id)["status"] == "ready"
    calls_before = len(generator.calls)

    with analyzing_users.acting_as("bob") as client:
        assert client.get(f"/api/documents/{alice_id}").status_code == 404
        assert client.post(f"/api/documents/{alice_id}/reanalyze", headers=CSRF).status_code == 404
        assert client.get("/api/documents").json()["items"] == []

    time.sleep(0.2)
    assert len(generator.calls) == calls_before
    owner_matches = count_rows(
        migrated_database_url,
        "SELECT count(*) FROM analyses a JOIN documents d ON d.id = a.document_id "
        "WHERE a.document_id = $1 AND a.user_id = d.user_id",
        uuid.UUID(alice_id),
    )
    assert owner_matches == 1


def test_each_users_documents_get_their_own_analysis(
    analyzing_users: Users, generator: FakeGenerator
) -> None:
    def respond(call: Any) -> str:
        owner = "alice" if "Alice" in call.prompt else "bob"
        return json.dumps({**VALID_ANALYSIS, "summary": f"{owner} summary", "tags": [owner]})

    generator.responder = respond
    ids = {}
    for name, text in (("alice", b"Alice text"), ("bob", b"Bob text")):
        with analyzing_users.acting_as(name) as client:
            ids[name] = upload(client, f"{name}.txt", text).json()["id"]

    for name in ("alice", "bob"):
        with analyzing_users.acting_as(name) as client:
            detail = wait_until_finished(client, ids[name])
            listed = client.get("/api/documents").json()["items"]
        assert detail["analysis"]["summary"] == f"{name} summary"
        assert [d["tags"] for d in listed] == [[name]]
