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
    # Processing time: from the worker's start, not from queueing.
    # (created_at comes from DuckDB's clock, started_at from Python's: not compared to the ms)
    assert detail["started_at"] <= detail["finished_at"]
    assert 0 <= detail["duration_sec"] < 60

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


def test_db_size_and_storage_per_array(client, day1_archive, make_archive) -> None:
    upload(client, day1_archive, make_archive(serial="777"))
    assert client.get("/api/admin/db-size").json()["db_bytes"] > 0
    s = client.get("/api/admin/storage").json()
    assert s["db_bytes"] == s["file_bytes"] + s["wal_bytes"]
    assert s["used_bytes"] > 0 and s["free_bytes"] >= 0 and s["memory_limit"]
    arrays = s["arrays"]
    assert len(arrays) == 2
    assert sum(a["raw_rows"] for a in arrays.values()) == s["raw_rows"]
    assert sum(a["est_bytes"] for a in arrays.values()) == pytest.approx(s["used_bytes"], abs=2)
    page = client.get("/").text
    assert 'data-size-array="' in page and 'id="db-size"' in page
