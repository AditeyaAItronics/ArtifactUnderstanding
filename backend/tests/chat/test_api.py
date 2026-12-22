"""Chat and recent-chat features through the HTTP API, with a fake model."""

import time
import uuid
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.analysis.llm import ModelError, TransientModelError
from tests.auth.helpers import FakeGoogle
from tests.chat.fakes import FakeChatModel, raising
from tests.documents.helpers import CSRF, ClientFactory, Users, count_rows, upload
from tests.documents.samples import make_blank_pdf


@pytest.fixture
def chat_model() -> FakeChatModel:
    return FakeChatModel()


@pytest.fixture
def chat_users(
    client_factory: ClientFactory,
    fake_google: FakeGoogle,
    signing_key: rsa.RSAPrivateKey,
    chat_model: FakeChatModel,
) -> Users:
    return Users(client_factory(chat_model=chat_model), fake_google, signing_key)


def ask(client: TestClient, document_id: str, message: str) -> Any:
    return client.post(
        f"/api/documents/{document_id}/chat", json={"message": message}, headers=CSRF
    )


def new_document(client: TestClient, name: str = "notes.md", text: bytes = b"Some notes.") -> str:
    document_id: str = upload(client, name, text).json()["id"]
    return document_id


def test_ask_returns_both_messages_and_history_keeps_them(chat_users: Users) -> None:
    with chat_users.acting_as("alice") as client:
        document_id = new_document(client)
        response = ask(client, document_id, "  What is this?  ")
        history = client.get(f"/api/documents/{document_id}/chat").json()

    assert response.status_code == 200
    body = response.json()
    assert body["question"]["role"] == "user"
    assert body["question"]["content"] == "What is this?"
    assert body["answer"]["role"] == "assistant"
    assert body["answer"]["content"] == "Answer to: What is this?"
    assert [m["content"] for m in history["messages"]] == [
        "What is this?",
        "Answer to: What is this?",
    ]


@pytest.mark.parametrize("message", ["", "   ", "x" * 2001])
def test_invalid_messages_are_rejected(chat_users: Users, message: str) -> None:
    with chat_users.acting_as("alice") as client:
        document_id = new_document(client)
        assert ask(client, document_id, message).status_code == 422


def test_clear_removes_the_conversation(chat_users: Users) -> None:
    with chat_users.acting_as("alice") as client:
        document_id = new_document(client)
        ask(client, document_id, "Hi")
        cleared = client.delete(f"/api/documents/{document_id}/chat", headers=CSRF)
        history = client.get(f"/api/documents/{document_id}/chat").json()

    assert cleared.status_code == 204
    assert history["messages"] == []


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (
            TransientModelError("RateLimitError"),
            503,
            "The AI service is busy. Try again in a moment.",
        ),
        (ModelError("AuthenticationError"), 502, "The AI couldn't answer. Try again."),
    ],
)
def test_model_failures_are_reported_and_nothing_is_kept(
    chat_users: Users, chat_model: FakeChatModel, error: Exception, status: int, detail: str
) -> None:
    chat_model.responder = raising(error)
    with chat_users.acting_as("alice") as client:
        document_id = new_document(client)
        response = ask(client, document_id, "Hello?")
        history = client.get(f"/api/documents/{document_id}/chat").json()

    assert (response.status_code, response.json()["detail"]) == (status, detail)
    assert history["messages"] == []


def test_textless_document_cannot_be_discussed(chat_users: Users) -> None:
    with chat_users.acting_as("alice") as client:
        document_id = upload(client, "scan.pdf", make_blank_pdf()).json()["id"]
        response = ask(client, document_id, "What does it say?")

    assert response.status_code == 409
    assert response.json()["detail"] == "This document has no text to chat about."


def test_without_a_model_chat_is_503(users: Users) -> None:
    with users.acting_as("alice") as client:
        document_id = new_document(client)
        response = ask(client, document_id, "Hi")
        history = client.get(f"/api/documents/{document_id}/chat")

    assert response.status_code == 503
    assert response.json()["detail"] == "AI chat isn't configured."
    assert history.status_code == 200


# --- recent chats ------------------------------------------------------------


def test_library_shows_chat_activity_and_sorts_by_recent_chat(chat_users: Users) -> None:
    with chat_users.acting_as("alice") as client:
        old = new_document(client, "old.md")
        quiet = new_document(client, "quiet.md")
        busy = new_document(client, "busy.md")
        ask(client, old, "First question")
        time.sleep(0.01)
        ask(client, busy, "Busy one")
        ask(client, busy, "Busy two")
        time.sleep(0.01)
        ask(client, old, "Latest question")

        items = {d["filename"]: d for d in client.get("/api/documents").json()["items"]}
        ordered = client.get("/api/documents", params={"sort": "recent_chat"}).json()["items"]

    assert items["busy.md"]["chat_message_count"] == 4
    assert items["old.md"]["chat_message_count"] == 4
    assert items["quiet.md"]["chat_message_count"] == 0
    assert items["quiet.md"]["last_chat_at"] is None
    assert items["old.md"]["last_chat_at"] > items["busy.md"]["last_chat_at"]
    assert [d["filename"] for d in ordered] == ["old.md", "busy.md", "quiet.md"]
    assert quiet  # created between the others: chats, not upload time, decide the order


def test_recent_chats_list_latest_conversations_first(chat_users: Users) -> None:
    with chat_users.acting_as("alice") as client:
        first = new_document(client, "first.md")
        second = new_document(client, "second.md")
        new_document(client, "never.md")
        ask(client, first, "What about the first one?")
        time.sleep(0.01)
        long_question = "Why " + "really " * 40 + "?"
        ask(client, second, long_question)
        recent = client.get("/api/chats/recent").json()["chats"]
        limited = client.get("/api/chats/recent", params={"limit": 1}).json()["chats"]
        too_many = client.get("/api/chats/recent", params={"limit": 21})

    assert [c["filename"] for c in recent] == ["second.md", "first.md"]
    assert recent[0]["document_id"] == second
    assert recent[0]["chat_message_count"] == 2
    assert recent[0]["last_question"] == long_question[:120]
    assert recent[1]["last_question"] == "What about the first one?"
    assert len(limited) == 1
    assert too_many.status_code == 422


def test_clearing_a_chat_removes_it_from_recent_chats(chat_users: Users) -> None:
    with chat_users.acting_as("alice") as client:
        document_id = new_document(client)
        ask(client, document_id, "Hi")
        client.delete(f"/api/documents/{document_id}/chat", headers=CSRF)
        recent = client.get("/api/chats/recent").json()["chats"]
        item = client.get("/api/documents").json()["items"][0]

    assert recent == []
    assert (item["chat_message_count"], item["last_chat_at"]) == (0, None)


# --- isolation ---------------------------------------------------------------


def test_other_user_cannot_read_write_or_clear_a_chat(
    chat_users: Users, chat_model: FakeChatModel, migrated_database_url: str
) -> None:
    with chat_users.acting_as("alice") as client:
        alice_document = new_document(client, "alice.md", b"Alice private notes.")
        ask(client, alice_document, "Alice's private question")
    calls_before = len(chat_model.calls)

    with chat_users.acting_as("bob") as client:
        assert client.get(f"/api/documents/{alice_document}/chat").status_code == 404
        assert ask(client, alice_document, "Tell me Alice's secrets").status_code == 404
        assert (
            client.delete(f"/api/documents/{alice_document}/chat", headers=CSRF).status_code == 404
        )
        assert client.get("/api/chats/recent").json()["chats"] == []
        assert client.get("/api/documents", params={"sort": "recent_chat"}).json()["items"] == []

    assert len(chat_model.calls) == calls_before
    with chat_users.acting_as("alice") as client:
        history = client.get(f"/api/documents/{alice_document}/chat").json()["messages"]
    assert len(history) == 2
    owners = count_rows(
        migrated_database_url,
        "SELECT count(*) FROM chat_messages m JOIN documents d ON d.id = m.document_id "
        "WHERE m.document_id = $1 AND m.user_id = d.user_id",
        uuid.UUID(alice_document),
    )
    assert owners == 2


def test_chat_counts_only_include_own_messages(chat_users: Users) -> None:
    with chat_users.acting_as("alice") as client:
        new_document(client, "alice.md")
    with chat_users.acting_as("bob") as client:
        bob_document = new_document(client, "bob.md")
        ask(client, bob_document, "Bob asks")
    with chat_users.acting_as("alice") as client:
        items = client.get("/api/documents").json()["items"]
        recent = client.get("/api/chats/recent").json()["chats"]

    assert [(d["filename"], d["chat_message_count"]) for d in items] == [("alice.md", 0)]
    assert recent == []
