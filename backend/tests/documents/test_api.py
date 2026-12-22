import uuid

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from tests.auth.helpers import FakeGoogle
from tests.documents.helpers import (
    CSRF,
    ClientFactory,
    Users,
    count_rows,
    upload,
)
from tests.documents.samples import make_blank_pdf, make_docx, make_encrypted_pdf, make_pdf

LONG_TEXT = "\n\n".join(f"Paragraph {i}. " + "Lorem ipsum dolor sit amet. " * 40 for i in range(20))


def test_upload_pdf_stores_text_and_chunks(users: Users, migrated_database_url: str) -> None:
    data = make_pdf(["Vendor contract", "Termination needs 60 days notice"])
    with users.acting_as("priya") as client:
        response = upload(client, "contract.pdf", data, "application/pdf")

    assert response.status_code == 201
    body = response.json()
    assert body["filename"] == "contract.pdf"
    assert body["mime_type"] == "application/pdf"
    assert body["status"] == "pending"
    assert body["error"] is None
    assert body["size_bytes"] == len(data)
    assert body["char_count"] > 20
    assert set(body) == {
        "id",
        "filename",
        "mime_type",
        "size_bytes",
        "char_count",
        "status",
        "error",
        "created_at",
        "tags",
        "doc_type",
        "snippet",
        "chat_message_count",
        "last_chat_at",
    }
    chunks = count_rows(
        migrated_database_url,
        "SELECT count(*) FROM document_chunks WHERE document_id = $1",
        uuid.UUID(body["id"]),
    )
    assert chunks == 1


def test_long_document_is_split_into_ordered_chunks(
    users: Users, migrated_database_url: str
) -> None:
    with users.acting_as("priya") as client:
        body = upload(client, "long.txt", LONG_TEXT.encode()).json()

    chunks = count_rows(
        migrated_database_url,
        "SELECT count(*) FROM document_chunks WHERE document_id = $1",
        uuid.UUID(body["id"]),
    )
    assert chunks > 5


def test_docx_upload(users: Users) -> None:
    with users.acting_as("priya") as client:
        response = upload(client, "handbook.docx", make_docx(["Vacation: 25 days"]))

    assert response.status_code == 201
    assert response.json()["status"] == "pending"


def test_scanned_pdf_is_saved_as_failed_with_reason(
    users: Users, migrated_database_url: str
) -> None:
    with users.acting_as("priya") as client:
        response = upload(client, "scan.pdf", make_blank_pdf())

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "failed"
    assert body["error"] == "No selectable text. Scanned PDFs aren't supported yet."
    assert (
        count_rows(
            migrated_database_url,
            "SELECT count(*) FROM document_chunks WHERE document_id = $1",
            uuid.UUID(body["id"]),
        )
        == 0
    )


def test_unsupported_file_is_415_and_not_stored(users: Users) -> None:
    with users.acting_as("priya") as client:
        response = upload(client, "photo.png", b"\x89PNG\r\n\x1a\n")
        listing = client.get("/api/documents").json()

    assert response.status_code == 415
    assert "supported" in response.json()["detail"]
    assert listing["total"] == 0


def test_password_protected_pdf_is_400(users: Users) -> None:
    with users.acting_as("priya") as client:
        response = upload(client, "locked.pdf", make_encrypted_pdf("x", user_password="pw"))

    assert response.status_code == 400
    assert "Password-protected" in response.json()["detail"]


def test_file_over_size_limit_is_413(
    client_factory: ClientFactory, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    client = client_factory(max_upload_mb=1)
    users = Users(client, fake_google, signing_key)
    with users.acting_as("priya") as signed_in:
        response = upload(signed_in, "big.txt", b"a" * (1024 * 1024 + 1))

    assert response.status_code == 413
    assert response.json()["detail"] == "Files can be up to 1 MB."


def test_document_limit_per_user_is_409(
    client_factory: ClientFactory, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    client = client_factory(max_documents_per_user=2)
    users = Users(client, fake_google, signing_key)
    with users.acting_as("priya") as signed_in:
        assert upload(signed_in, "a.txt", b"one").status_code == 201
        assert upload(signed_in, "b.txt", b"two").status_code == 201
        response = upload(signed_in, "c.txt", b"three")

    assert response.status_code == 409
    assert "limit of 2 documents" in response.json()["detail"]


def test_filename_is_cleaned(users: Users) -> None:
    with users.acting_as("priya") as client:
        response = upload(client, "../../etc/evil.txt", b"text")

    assert response.json()["filename"] == "evil.txt"


def test_upload_requires_sign_in(client: TestClient) -> None:
    assert upload(client, "a.txt", b"text").status_code == 401


def test_upload_requires_csrf_header(users: Users) -> None:
    with users.acting_as("priya") as client:
        response = client.post("/api/documents", files={"file": ("a.txt", b"text", "text/plain")})

    assert response.status_code == 403


def test_upload_without_file_is_422(users: Users) -> None:
    with users.acting_as("priya") as client:
        assert client.post("/api/documents", headers=CSRF).status_code == 422


def test_list_is_newest_first_and_paginated(users: Users) -> None:
    with users.acting_as("priya") as client:
        for name in ("first.txt", "second.txt", "third.txt"):
            upload(client, name, name.encode())
        page_one = client.get("/api/documents", params={"page_size": 2}).json()
        page_two = client.get("/api/documents", params={"page_size": 2, "page": 2}).json()

    assert page_one["total"] == 3
    assert [d["filename"] for d in page_one["items"]] == ["third.txt", "second.txt"]
    assert [d["filename"] for d in page_two["items"]] == ["first.txt"]
    assert (page_one["page"], page_one["page_size"]) == (1, 2)


def test_page_size_is_capped(users: Users) -> None:
    with users.acting_as("priya") as client:
        assert client.get("/api/documents", params={"page_size": 51}).status_code == 422
        assert client.get("/api/documents", params={"page": 0}).status_code == 422


def test_get_and_text(users: Users) -> None:
    with users.acting_as("priya") as client:
        created = upload(client, "notes.md", b"# Roadmap\n\nHire two engineers").json()
        detail = client.get(f"/api/documents/{created['id']}")
        text = client.get(f"/api/documents/{created['id']}/text")

    assert detail.status_code == 200
    assert detail.json() == {**created, "analysis": None}
    assert text.json() == {"id": created["id"], "text": "# Roadmap\n\nHire two engineers"}


def test_delete_removes_document_and_chunks(users: Users, migrated_database_url: str) -> None:
    with users.acting_as("priya") as client:
        created = upload(client, "long.txt", LONG_TEXT.encode()).json()
        deleted = client.delete(f"/api/documents/{created['id']}", headers=CSRF)
        after = client.get(f"/api/documents/{created['id']}")

    assert deleted.status_code == 204
    assert after.status_code == 404
    assert (
        count_rows(
            migrated_database_url,
            "SELECT count(*) FROM document_chunks WHERE document_id = $1",
            uuid.UUID(created["id"]),
        )
        == 0
    )


def test_unknown_document_is_404(users: Users) -> None:
    with users.acting_as("priya") as client:
        missing = uuid.uuid4()
        assert client.get(f"/api/documents/{missing}").status_code == 404
        assert client.get(f"/api/documents/{missing}/text").status_code == 404
        assert client.delete(f"/api/documents/{missing}", headers=CSRF).status_code == 404
