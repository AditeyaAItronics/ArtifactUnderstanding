from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def make_client(tmp_path: Path) -> TestClient:
    settings = Settings(_env_file=None, static_dir=tmp_path, database_url=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings))


def test_mutating_api_request_without_header_is_403(tmp_path: Path) -> None:
    response = make_client(tmp_path).post("/api/anything")

    assert response.status_code == 403
    assert response.json() == {"detail": "Missing X-Requested-With header"}


def test_mutating_api_request_with_header_passes_csrf_check(tmp_path: Path) -> None:
    response = make_client(tmp_path).post("/api/anything", headers={"X-Requested-With": "fetch"})

    assert response.status_code != 403


def test_safe_methods_need_no_header(tmp_path: Path) -> None:
    assert make_client(tmp_path).get("/api/health").status_code == 200
