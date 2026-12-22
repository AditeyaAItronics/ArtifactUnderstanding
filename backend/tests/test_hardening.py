"""Security headers, request ids, generic 500s, and logs that never carry user content."""

import logging
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.config import Settings
from app.db import create_engine
from app.logging_config import configure_logging
from app.main import create_app
from app.security import harden

CSRF = {"X-Requested-With": "fetch"}


def settings(tmp_path: Path, **overrides: object) -> Settings:
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    return Settings(_env_file=None, static_dir=tmp_path, database_url=None, **overrides)  # type: ignore[call-arg]


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(settings(tmp_path)))


def csp_directives(response_headers: dict[str, str]) -> dict[str, list[str]]:
    policy = response_headers["content-security-policy"]
    return {
        name: values
        for name, *values in (part.strip().split() for part in policy.split(";") if part.strip())
    }


# --- headers -----------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/health", "/", "/some/client/route", "/api/nope"])
def test_every_response_carries_the_security_headers(client: TestClient, path: str) -> None:
    headers = client.get(path).headers

    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["cross-origin-opener-policy"] == "same-origin"
    assert "camera=()" in headers["permissions-policy"]
    csp = csp_directives(dict(headers))
    assert csp["default-src"] == ["'self'"]
    assert csp["script-src"] == ["'self'"]
    assert csp["style-src"] == ["'self'"]
    assert csp["frame-ancestors"] == ["'none'"]
    assert csp["object-src"] == ["'none'"]
    assert csp["base-uri"] == ["'self'"]
    assert csp["connect-src"] == ["'self'"]
    assert csp["img-src"] == ["'self'", "data:", "https://*.googleusercontent.com"]
    assert "'unsafe-inline'" not in headers["content-security-policy"]
    assert "'unsafe-eval'" not in headers["content-security-policy"]


def test_error_responses_are_covered_too(client: TestClient) -> None:
    response = client.post("/api/documents")  # no CSRF header: rejected by the middleware

    assert response.status_code == 403
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "x-request-id" in response.headers


def test_api_responses_are_never_cached_but_the_app_shell_keeps_its_own_policy(
    client: TestClient,
) -> None:
    assert client.get("/api/health").headers["cache-control"] == "no-store"
    assert client.get("/api/nope").headers["cache-control"] == "no-store"
    assert client.get("/").headers["cache-control"] == "no-cache"


def test_hsts_only_when_served_over_https(tmp_path: Path) -> None:
    plain = TestClient(create_app(settings(tmp_path)))
    secure = TestClient(create_app(settings(tmp_path, public_base_url="https://app.example.com")))

    assert "strict-transport-security" not in plain.get("/api/health").headers
    hsts = secure.get("/api/health").headers["strict-transport-security"]
    assert hsts == "max-age=31536000"


# --- request ids and errors --------------------------------------------------


def test_each_response_gets_its_own_request_id_and_ignores_the_callers(
    client: TestClient,
) -> None:
    first = client.get("/api/health", headers={"X-Request-ID": "attacker\r\nSet-Cookie: x=1"})
    second = client.get("/api/health")

    assert re.fullmatch(r"[0-9a-f]{32}", first.headers["x-request-id"])
    assert first.headers["x-request-id"] != second.headers["x-request-id"]
    assert "set-cookie" not in first.headers


@pytest.fixture
def broken_client(tmp_path: Path) -> Iterator[TestClient]:
    app = FastAPI()
    harden(app, settings(tmp_path))

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("internal detail: password=hunter2 /srv/app/secret.py")

    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def test_unhandled_errors_give_a_generic_body_and_a_reference(
    broken_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        response = broken_client.get("/boom")

    request_id = response.headers["x-request-id"]
    assert response.status_code == 500
    assert response.json() == {"detail": f"Something went wrong. Reference: {request_id}"}
    assert "hunter2" not in response.text and "secret.py" not in response.text
    assert response.headers["x-content-type-options"] == "nosniff"
    # The full details are in the server log, findable by that reference.
    logged = [r for r in caplog.records if request_id in r.getMessage()]
    assert logged and logged[0].exc_info is not None


# --- logs --------------------------------------------------------------------


def test_the_request_log_has_the_path_but_never_the_query(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.access"):
        response = client.get("/api/documents?q=confidential-merger-plans&tag=secret")

    records = [r.getMessage() for r in caplog.records if r.name == "app.access"]
    assert len(records) == 1
    line = records[0]
    assert "/api/documents" in line and "401" in line
    assert response.headers["x-request-id"] in line
    assert "confidential" not in line and "tag=" not in line and "?" not in line


def test_the_servers_own_access_log_is_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logging, "basicConfig", lambda **_: None)  # no global handler in tests
    access = logging.getLogger("uvicorn.access")
    before = (access.disabled, access.propagate)
    try:
        configure_logging()
        assert access.disabled is True
    finally:
        access.disabled, access.propagate = before


async def test_database_errors_do_not_echo_document_text(migrated_database_url: str) -> None:
    engine = create_engine(
        Settings(_env_file=None, database_url=migrated_database_url)  # type: ignore[call-arg]
    )
    assert engine is not None
    try:
        async with engine.connect() as connection:
            with pytest.raises(DBAPIError) as raised:
                await connection.execute(
                    text("INSERT INTO documents (filename) VALUES (:filename)"),
                    {"filename": "TOP-SECRET-CONTRACT-TEXT"},
                )
    finally:
        await engine.dispose()

    assert "TOP-SECRET-CONTRACT-TEXT" not in str(raised.value)
