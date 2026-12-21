from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def build_static(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (tmp_path / "assets" / "app-abc123.js").write_text("console.log(1)", encoding="utf-8")
    return tmp_path


def make_client(static_dir: Path) -> TestClient:
    settings = Settings(_env_file=None, static_dir=static_dir, database_url=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings))


def test_root_serves_index(tmp_path: Path) -> None:
    client = make_client(build_static(tmp_path))

    response = client.get("/")

    assert response.status_code == 200
    assert "id=root" in response.text


def test_client_route_falls_back_to_index(tmp_path: Path) -> None:
    client = make_client(build_static(tmp_path))

    response = client.get("/documents/123")

    assert response.status_code == 200
    assert "id=root" in response.text


def test_hashed_asset_served_with_long_cache(tmp_path: Path) -> None:
    client = make_client(build_static(tmp_path))

    response = client.get("/assets/app-abc123.js")

    assert response.status_code == 200
    assert "immutable" in response.headers["cache-control"]


def test_head_request_supported(tmp_path: Path) -> None:
    client = make_client(build_static(tmp_path))

    response = client.head("/assets/app-abc123.js")

    assert response.status_code == 200


def test_unknown_api_route_is_json_404_not_index(tmp_path: Path) -> None:
    client = make_client(build_static(tmp_path))

    response = client.get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")


def test_path_traversal_does_not_escape_static_dir(tmp_path: Path) -> None:
    static = tmp_path / "static"
    static.mkdir()
    build_static(static)
    (tmp_path / "secret.txt").write_text("top secret", encoding="utf-8")
    client = make_client(static)

    response = client.get("/..%2Fsecret.txt")

    assert "top secret" not in response.text


def test_missing_build_returns_503_page(tmp_path: Path) -> None:
    client = make_client(tmp_path / "nope")

    response = client.get("/")

    assert response.status_code == 503
