import asyncio
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import asyncpg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.main import create_app
from tests.auth.conftest import (
    CLIENT_ID,
    FakeGoogle,
    auth_settings,
    make_id_token,
    sign_in,
    start_login,
)

CSRF = {"X-Requested-With": "fetch"}


def test_login_redirects_to_google_with_pkce_state_and_nonce(client: TestClient) -> None:
    response = client.get("/api/auth/google/login", follow_redirects=False)

    location = urlparse(response.headers["location"])
    assert location.netloc == "accounts.google.com"
    params = start_login(client)
    assert params["client_id"] == CLIENT_ID
    assert params["redirect_uri"] == "http://localhost:8000/api/auth/google/callback"
    assert params["response_type"] == "code"
    assert params["scope"] == "openid email profile"
    assert params["code_challenge_method"] == "S256"
    assert len(params["code_challenge"]) >= 43
    assert len(params["state"]) >= 32
    assert len(params["nonce"]) >= 32
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie


def test_full_sign_in_creates_session_and_me_returns_user(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    response = sign_in(client, fake_google, signing_key, email="priya@example.com", name="Priya")

    assert response.status_code in (302, 303, 307)
    assert response.headers["location"] == "/"
    session_cookie = [
        c for c in response.headers.get_list("set-cookie") if c.startswith("session=")
    ]
    assert session_cookie and "HttpOnly" in session_cookie[0]
    me = client.get("/api/me")
    assert me.status_code == 200
    body = me.json()
    assert body["email"] == "priya@example.com"
    assert body["name"] == "Priya"
    assert set(body) == {"id", "email", "name", "avatar_url"}


def test_token_exchange_sends_pkce_verifier_and_redirect_uri(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    sign_in(client, fake_google, signing_key)

    request = fake_google.token_requests[-1]
    assert request["code"] == "auth-code"
    assert request["grant_type"] == "authorization_code"
    assert request["redirect_uri"] == "http://localhost:8000/api/auth/google/callback"
    assert len(request["code_verifier"]) >= 43


def test_signing_in_again_updates_profile_and_keeps_same_user(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    sign_in(client, fake_google, signing_key, sub="google-stable-1", name="Old Name")
    first_id = client.get("/api/me").json()["id"]
    client.cookies.clear()

    sign_in(client, fake_google, signing_key, sub="google-stable-1", name="New Name")
    me = client.get("/api/me").json()

    assert me["id"] == first_id
    assert me["name"] == "New Name"


def test_state_mismatch_is_rejected_without_session(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    params = start_login(client)
    fake_google.next_id_token = make_id_token(signing_key, nonce=params["nonce"])

    response = client.get(
        "/api/auth/google/callback",
        params={"code": "auth-code", "state": "attacker-state"},
        follow_redirects=False,
    )

    assert response.headers["location"] == "/login?error=failed"
    assert client.get("/api/me").status_code == 401
    assert fake_google.token_requests == []


def test_callback_without_login_cookie_is_rejected(
    client: TestClient, fake_google: FakeGoogle
) -> None:
    response = client.get(
        "/api/auth/google/callback",
        params={"code": "auth-code", "state": "x" * 43},
        follow_redirects=False,
    )

    assert response.headers["location"] == "/login?error=failed"
    assert fake_google.token_requests == []


def test_user_cancelling_at_google_redirects_with_cancelled(client: TestClient) -> None:
    params = start_login(client)

    response = client.get(
        "/api/auth/google/callback",
        params={"error": "access_denied", "state": params["state"]},
        follow_redirects=False,
    )

    assert response.headers["location"] == "/login?error=cancelled"


def test_invalid_id_token_is_rejected(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    response = sign_in(client, fake_google, signing_key, email_verified=False)

    assert response.headers["location"] == "/login?error=failed"
    assert client.get("/api/me").status_code == 401


def test_login_state_cookie_is_single_use(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    params = start_login(client)
    fake_google.next_id_token = make_id_token(signing_key, nonce=params["nonce"])
    query = {"code": "auth-code", "state": params["state"]}
    client.get("/api/auth/google/callback", params=query, follow_redirects=False)
    client.cookies.delete("session")

    replay = client.get("/api/auth/google/callback", params=query, follow_redirects=False)

    assert replay.headers["location"] == "/login?error=failed"


def test_me_without_session_is_401(client: TestClient) -> None:
    assert client.get("/api/me").status_code == 401


def plant_session(client: TestClient, value: str) -> None:
    client.cookies.clear()
    client.cookies.set("session", value)


def test_plant_session_helper_sends_the_cookie(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    # Guard: the negative tests below are only meaningful if a planted cookie is sent.
    sign_in(client, fake_google, signing_key)
    good = client.cookies["session"]

    plant_session(client, good)

    assert client.get("/api/me").status_code == 200


def mint_session(client: TestClient, monkeypatch: pytest.MonkeyPatch, age_seconds: float) -> str:
    """A validly signed session for the signed-in user, issued age_seconds ago."""
    user_id = uuid.UUID(client.get("/api/me").json()["id"])
    issued = time.time() - age_seconds
    with monkeypatch.context() as patch:
        patch.setattr(time, "time", lambda: issued)
        token: str = client.app.state.auth.codec.dump_session(user_id)  # type: ignore[attr-defined]
    return token


def test_tampered_session_cookie_is_401(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    sign_in(client, fake_google, signing_key)
    value = client.cookies["session"]
    tampered = value[:-4] + ("AAAA" if not value.endswith("AAAA") else "BBBB")

    plant_session(client, tampered)

    assert client.get("/api/me").status_code == 401


def test_forged_session_for_another_user_id_is_401(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    from itsdangerous import URLSafeTimedSerializer

    sign_in(client, fake_google, signing_key)
    forged = URLSafeTimedSerializer("wrong-secret-" + "x" * 40, salt="session").dumps(
        {"uid": str(uuid.uuid4()), "iat": int(time.time())}
    )

    plant_session(client, forged)

    assert client.get("/api/me").status_code == 401


def test_expired_session_is_401(
    client: TestClient,
    fake_google: FakeGoogle,
    signing_key: rsa.RSAPrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sign_in(client, fake_google, signing_key)
    eight_days_old = mint_session(client, monkeypatch, age_seconds=8 * 86400)

    plant_session(client, eight_days_old)

    assert client.get("/api/me").status_code == 401


def test_session_older_than_a_day_is_refreshed(
    client: TestClient,
    fake_google: FakeGoogle,
    signing_key: rsa.RSAPrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sign_in(client, fake_google, signing_key)
    two_days_old = mint_session(client, monkeypatch, age_seconds=2 * 86400)
    plant_session(client, two_days_old)

    response = client.get("/api/me")

    assert response.status_code == 200
    refreshed = [
        c.split(";")[0].removeprefix("session=")
        for c in response.headers.get_list("set-cookie")
        if c.startswith("session=")
    ]
    assert len(refreshed) == 1
    assert refreshed[0] != two_days_old
    plant_session(client, refreshed[0])
    assert client.get("/api/me").status_code == 200


def test_fresh_session_is_not_reissued(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    sign_in(client, fake_google, signing_key)

    response = client.get("/api/me")

    assert response.headers.get_list("set-cookie") == []


def test_deleted_user_session_is_401(
    client: TestClient,
    fake_google: FakeGoogle,
    signing_key: rsa.RSAPrivateKey,
    migrated_database_url: str,
) -> None:
    sign_in(client, fake_google, signing_key, sub="google-to-delete")

    async def delete_user() -> None:
        connection = await asyncpg.connect(migrated_database_url)
        try:
            await connection.execute("DELETE FROM users WHERE google_sub = 'google-to-delete'")
        finally:
            await connection.close()

    asyncio.run(delete_user())

    assert client.get("/api/me").status_code == 401


def test_logout_requires_csrf_header(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    sign_in(client, fake_google, signing_key)

    blocked = client.post("/api/auth/logout")

    assert blocked.status_code == 403
    assert client.get("/api/me").status_code == 200


def test_logout_clears_session(
    client: TestClient, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> None:
    sign_in(client, fake_google, signing_key)

    response = client.post("/api/auth/logout", headers=CSRF)

    assert response.status_code == 204
    assert client.get("/api/me").status_code == 401


def test_sign_in_disabled_when_not_configured(tmp_path: Path) -> None:
    app = create_app(auth_settings(tmp_path, None, google_client_secret=None))
    with TestClient(app) as client:
        assert client.get("/api/auth/google/login", follow_redirects=False).status_code == 503
        assert client.get("/api/me").status_code == 401


def test_short_session_secret_disables_sign_in(tmp_path: Path) -> None:
    app = create_app(auth_settings(tmp_path, None, session_secret="too-short"))
    with TestClient(app) as client:
        assert client.get("/api/auth/google/login", follow_redirects=False).status_code == 503


def test_https_base_url_uses_secure_host_prefixed_cookies(
    tmp_path: Path, migrated_database_url: str, fake_google: FakeGoogle
) -> None:
    settings = auth_settings(
        tmp_path, migrated_database_url, public_base_url="https://app.example.com"
    )
    app = create_app(settings, google=fake_google)
    with TestClient(app, base_url="https://app.example.com") as client:
        response = client.get("/api/auth/google/login", follow_redirects=False)

    cookie = response.headers["set-cookie"]
    assert cookie.startswith("__Host-")
    assert "Secure" in cookie
    assert "Path=/" in cookie
