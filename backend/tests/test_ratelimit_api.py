"""Per-user limits through the HTTP API."""

import json
from typing import Any

from cryptography.hazmat.primitives.asymmetric import rsa

from tests.analysis.fakes import VALID_ANALYSIS, FakeGenerator, scripted
from tests.analysis.test_api import wait_until_finished
from tests.auth.helpers import FakeGoogle
from tests.chat.fakes import FakeChatModel
from tests.documents.helpers import CSRF, ClientFactory, Users, upload


def users_with(
    client_factory: ClientFactory,
    fake_google: FakeGoogle,
    key: rsa.RSAPrivateKey,
    **settings: Any,
) -> tuple[Users, FakeChatModel, FakeGenerator]:
    model, generator = FakeChatModel(), FakeGenerator()
    client = client_factory(generator=generator, chat_model=model, **settings)
    return Users(client, fake_google, key), model, generator


def ask(client: Any, document_id: str) -> Any:
    return client.post(f"/api/documents/{document_id}/chat", json={"message": "hi"}, headers=CSRF)


def test_chat_is_limited_per_user_and_the_model_is_not_called(
    client_factory: ClientFactory, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    users, model, _ = users_with(
        client_factory, fake_google, signing_key, rate_limit_chats_per_minute=2
    )
    with users.acting_as("alice") as client:
        document_id = upload(client, "a.txt", b"Some text.").json()["id"]
        statuses = [ask(client, document_id).status_code for _ in range(3)]
        blocked = ask(client, document_id)
    calls = len(model.calls)

    assert statuses == [200, 200, 429]
    assert blocked.status_code == 429
    assert 1 <= int(blocked.headers["retry-after"]) <= 30
    assert blocked.json()["detail"].startswith("You're going too fast. Try again in ")
    assert calls == 2
    with users.acting_as("bob") as client:
        bob_document = upload(client, "b.txt", b"Bob text.").json()["id"]
        assert ask(client, bob_document).status_code == 200  # Alice's limit is not Bob's


def test_uploads_are_limited_and_nothing_is_stored_past_the_limit(
    client_factory: ClientFactory,
    fake_google: FakeGoogle,
    signing_key: rsa.RSAPrivateKey,
    migrated_database_url: str,
) -> None:
    users, _, _ = users_with(
        client_factory, fake_google, signing_key, rate_limit_uploads_per_hour=2
    )
    with users.acting_as("alice") as client:
        results = [upload(client, f"{n}.txt", b"text").status_code for n in range(3)]
        listed = client.get("/api/documents").json()["total"]

    assert results == [201, 201, 429]
    assert listed == 2


def test_reanalyze_is_limited(
    client_factory: ClientFactory, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    users, _, generator = users_with(
        client_factory, fake_google, signing_key, rate_limit_reanalyze_per_hour=1
    )
    generator.responder = scripted(json.dumps(VALID_ANALYSIS))
    with users.acting_as("alice") as client:
        document_id = upload(client, "a.txt", b"Some text.").json()["id"]
        wait_until_finished(client, document_id)
        first = client.post(f"/api/documents/{document_id}/reanalyze", headers=CSRF)
        wait_until_finished(client, document_id)
        second = client.post(f"/api/documents/{document_id}/reanalyze", headers=CSRF)

    assert (first.status_code, second.status_code) == (202, 429)


def test_a_limit_of_zero_turns_it_off(
    client_factory: ClientFactory, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    users, _, _ = users_with(
        client_factory, fake_google, signing_key, rate_limit_chats_per_minute=0
    )
    with users.acting_as("alice") as client:
        document_id = upload(client, "a.txt", b"Some text.").json()["id"]
        assert [ask(client, document_id).status_code for _ in range(15)] == [200] * 15


def test_signed_out_requests_get_401_not_a_rate_limit(
    client_factory: ClientFactory, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    users, _, _ = users_with(
        client_factory, fake_google, signing_key, rate_limit_chats_per_minute=1
    )
    users.client.cookies.clear()

    statuses = {
        users.client.post(
            "/api/documents/00000000-0000-0000-0000-000000000000/chat",
            json={"message": "hi"},
            headers=CSRF,
        ).status_code
        for _ in range(3)
    }

    assert statuses == {401}
