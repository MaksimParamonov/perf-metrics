from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(data_dir=tmp_path / "data")
    with TestClient(create_app(settings)) as c:
        yield c


def upload(client: TestClient, *paths: Path, **data) -> dict:
    files = [("files", (p.name, p.read_bytes(), "application/zip")) for p in paths]
    resp = client.post("/api/uploads", files=files, data=data)
    assert resp.status_code == 200, resp.text
    client.app.state.uploads.wait_idle()
    return resp.json()


def test_health(client) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_home_page(client) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Arrays" in resp.text  # page shell renders


def test_upload_single_and_status(client, day1_archive) -> None:
    body = upload(client, day1_archive)
    [u] = body["uploads"]
    assert u["status"] == "queued"
    detail = client.get(f"/api/uploads/{u['upload_id']}").json()
    assert detail["status"] == "done"
    assert detail["points"] == 90
    assert detail["interval_sec"] == 60
    assert detail["period_from"].startswith("2026-11-10T23:57")
    assert any("LU" in w["message"] for w in detail["warnings"])

    arrays = client.get("/api/arrays").json()
    assert len(arrays) == 1
    assert arrays[0]["serial"] == "123456"
    assert arrays[0]["uploads"] == 1
    assert arrays[0]["data_to"].startswith("2026-11-11T00:01")


def test_upload_not_found(client) -> None:
    assert client.get("/api/uploads/999").status_code == 404
    assert client.get("/api/batches/999").status_code == 404


def test_upload_requires_files(client) -> None:
    assert client.post("/api/uploads").status_code == 422


def test_upload_too_large(tmp_path, day1_archive) -> None:
    settings = Settings(data_dir=tmp_path / "d", max_upload_mb=0)
    with TestClient(create_app(settings)) as c:
        [u] = upload(c, day1_archive)["uploads"]
    assert u["status"] == "failed" and "exceeds" in u["error"]
