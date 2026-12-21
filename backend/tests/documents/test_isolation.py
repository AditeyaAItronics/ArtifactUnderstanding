"""Two signed-in users: neither can list, read, or delete the other's documents, and a
foreign document id is indistinguishable from one that never existed."""

import uuid

from cryptography.hazmat.primitives.asymmetric import rsa

from tests.auth.helpers import FakeGoogle
from tests.documents.conftest import CSRF, ClientFactory, Users, count_rows, upload


def test_other_users_documents_are_invisible(users: Users, migrated_database_url: str) -> None:
    with users.acting_as("alice") as client:
        upload(client, "alice-secret.txt", b"alice private text")
    with users.acting_as("bob") as client:
        upload(client, "bob-notes.txt", b"bob text")
        listing = client.get("/api/documents").json()

    assert [d["filename"] for d in listing["items"]] == ["bob-notes.txt"]
    assert listing["total"] == 1


def test_foreign_document_id_looks_exactly_like_a_missing_one(users: Users) -> None:
    with users.acting_as("alice") as client:
        alice_id = upload(client, "alice-secret.txt", b"alice private text").json()["id"]
    missing_id = str(uuid.uuid4())

    with users.acting_as("bob") as client:
        for path in ("/api/documents/{}", "/api/documents/{}/text"):
            foreign = client.get(path.format(alice_id))
            missing = client.get(path.format(missing_id))
            assert foreign.status_code == missing.status_code == 404
            assert foreign.json() == missing.json()
        foreign_delete = client.delete(f"/api/documents/{alice_id}", headers=CSRF)
        missing_delete = client.delete(f"/api/documents/{missing_id}", headers=CSRF)

    assert foreign_delete.status_code == missing_delete.status_code == 404
    assert foreign_delete.json() == missing_delete.json()


def test_other_user_cannot_delete(users: Users, migrated_database_url: str) -> None:
    with users.acting_as("alice") as client:
        alice_id = upload(client, "keep-me.txt", b"important").json()["id"]
    with users.acting_as("bob") as client:
        client.delete(f"/api/documents/{alice_id}", headers=CSRF)

    with users.acting_as("alice") as client:
        assert client.get(f"/api/documents/{alice_id}").status_code == 200
    assert (
        count_rows(
            migrated_database_url,
            "SELECT count(*) FROM documents WHERE id = $1",
            uuid.UUID(alice_id),
        )
        == 1
    )


def test_document_limit_counts_only_own_documents(
    client_factory: ClientFactory, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    users = Users(client_factory(max_documents_per_user=1), fake_google, signing_key)
    with users.acting_as("alice") as client:
        assert upload(client, "a.txt", b"alice").status_code == 201
    with users.acting_as("bob") as client:
        assert upload(client, "b.txt", b"bob").status_code == 201


def test_uploaded_rows_are_owned_by_uploader(users: Users, migrated_database_url: str) -> None:
    with users.acting_as("alice") as client:
        doc_id = uuid.UUID(upload(client, "a.txt", b"alice text").json()["id"])
        me = uuid.UUID(client.get("/api/me").json()["id"])

    owners = count_rows(
        migrated_database_url,
        "SELECT count(DISTINCT user_id) FROM document_chunks WHERE document_id = $1 "
        "AND user_id = $2",
        doc_id,
        me,
    )
    assert owners == 1
