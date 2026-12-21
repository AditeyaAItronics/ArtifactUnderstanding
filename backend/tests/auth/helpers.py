"""Auth test helpers.

ID tokens are real RS256 JWTs signed with a throwaway RSA key, so the production
verification code runs unchanged. Only Google's two network calls (token exchange and
JWKS key lookup) are replaced, by overriding them in FakeGoogle.
"""

import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.auth.google import GoogleOAuthClient
from app.config import Settings
from app.main import create_app

CLIENT_ID = "test-client.apps.googleusercontent.com"
SESSION_SECRET = "s" * 48


@pytest.fixture(scope="session")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def other_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_id_token(key: rsa.RSAPrivateKey, **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": f"google-{uuid.uuid4()}",
        "email": "priya@example.com",
        "email_verified": True,
        "name": "Priya A",
        "picture": "https://lh3.googleusercontent.com/a/priya",
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test-key"})


class FakeGoogle(GoogleOAuthClient):
    def __init__(self, public_key: Any) -> None:
        super().__init__(client_id=CLIENT_ID, client_secret="test-secret")
        self.public_key = public_key
        self.next_id_token: str | None = None
        self.token_requests: list[dict[str, str]] = []

    async def _post_token(self, data: dict[str, str]) -> dict[str, Any]:
        self.token_requests.append(data)
        return {"id_token": self.next_id_token}

    async def _signing_key(self, id_token: str) -> Any:
        return self.public_key


def auth_settings(tmp_path: Path, database_url: str | None, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "static_dir": tmp_path,
        "database_url": database_url,
        "google_client_id": CLIENT_ID,
        "google_client_secret": "test-secret",
        "session_secret": SESSION_SECRET,
        "public_base_url": "http://localhost:8000",
        # Never a real model in tests, even when GROQ_API_KEY is set in the shell.
        "groq_api_key": None,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture
def fake_google(signing_key: rsa.RSAPrivateKey) -> FakeGoogle:
    return FakeGoogle(signing_key.public_key())


@pytest.fixture
def client(
    tmp_path: Path, migrated_database_url: str, fake_google: FakeGoogle
) -> Iterator[TestClient]:
    app = create_app(auth_settings(tmp_path, migrated_database_url), google=fake_google)
    with TestClient(app, base_url="http://localhost:8000") as test_client:
        yield test_client


def start_login(client: TestClient) -> dict[str, str]:
    response = client.get("/api/auth/google/login", follow_redirects=False)
    assert response.status_code in (302, 307)
    query = parse_qs(urlparse(response.headers["location"]).query)
    return {key: values[0] for key, values in query.items()}


def sign_in(
    client: TestClient,
    fake_google: FakeGoogle,
    key: rsa.RSAPrivateKey,
    **claims: Any,
) -> Any:
    """Run the whole browser flow and return the callback response."""
    params = start_login(client)
    fake_google.next_id_token = make_id_token(key, nonce=params["nonce"], **claims)
    return client.get(
        "/api/auth/google/callback",
        params={"code": "auth-code", "state": params["state"]},
        follow_redirects=False,
    )
