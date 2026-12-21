from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def make_client(tmp_path: Path, **overrides: object) -> TestClient:
    settings = Settings(_env_file=None, static_dir=tmp_path, **overrides)  # type: ignore[call-arg]
    return TestClient(create_app(settings))


def test_health_ok_without_database(tmp_path: Path) -> None:
    client = make_client(tmp_path, database_url=None)

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "not_configured"}


def test_health_ok_with_reachable_database(tmp_path: Path, migrated_database_url: str) -> None:
    client = make_client(tmp_path, database_url=migrated_database_url)

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_503_when_database_unreachable(tmp_path: Path) -> None:
    client = make_client(
        tmp_path,
        database_url="postgresql://nobody:nothing@127.0.0.1:1/none",
        db_connect_timeout_seconds=2,
    )

    response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unavailable"}
