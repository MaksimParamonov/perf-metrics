from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.connection import Database
from app.main import create_app
from app.services.uploads import UploadService
from tests.test_api import upload


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        yield c


def test_batch_of_several_archives(client, day1_archive, day2_archive, make_archive) -> None:
    other = make_archive(name="other_array.zip", serial="999")
    body = upload(client, day1_archive, day2_archive, other)
    batch = client.get(f"/api/batches/{body['batch_id']}").json()
    assert batch["files_total"] == 3
    assert batch["complete"] is True
    assert batch["counts"] == {"done": 3}
    arrays = {a["serial"]: a for a in client.get("/api/arrays").json()}
    assert set(arrays) == {"123456", "999"}
    assert arrays["123456"]["uploads"] == 2
    assert arrays["123456"]["data_from"].startswith("2026-11-10T23:57")
    assert arrays["123456"]["data_to"].startswith("2026-11-11T00:04")


def test_broken_file_does_not_stop_others(client, day1_archive, day2_archive, tmp_path) -> None:
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"this is not a zip")
    body = upload(client, day1_archive, broken, day2_archive)
    batch = client.get(f"/api/batches/{body['batch_id']}").json()
    by_name = {u["filename"]: u for u in batch["uploads"]}
    assert by_name["broken.zip"]["status"] == "failed"
    assert "archive" in by_name["broken.zip"]["error"]
    assert by_name[day1_archive.name]["status"] == "done"
    assert by_name[day2_archive.name]["status"] == "done"
    assert batch["counts"] == {"done": 2, "failed": 1}


def test_duplicate_in_batch_and_reupload_skipped(client, day1_archive, tmp_path) -> None:
    copy = tmp_path / "copy_of_day1.zip"
    copy.write_bytes(day1_archive.read_bytes())
    body = upload(client, day1_archive, copy)
    statuses = [u["status"] for u in body["uploads"]]
    assert statuses == ["queued", "skipped"]
    assert body["uploads"][1]["error"] == "already uploaded"

    again = upload(client, day1_archive)
    assert again["uploads"][0]["status"] == "skipped"
    batch = client.get(f"/api/batches/{again['batch_id']}").json()
    assert batch["complete"] is True and batch["counts"] == {"skipped": 1}
    assert batch["uploads"][0]["started_at"] is None  # never processed: no time shown
    assert batch["uploads"][0]["duration_sec"] is None
    detail = client.get(f"/api/uploads/{body['uploads'][0]['upload_id']}").json()
    assert detail["points"] == 90


def test_needs_array_then_manual_array(client, make_archive) -> None:
    no_meta = make_archive(
        name="nometa.zip",
        transform=lambda rel, data: b"" if rel.endswith("export_metadata.csv") else data,
    )
    [u] = upload(client, no_meta)["uploads"]
    assert client.get(f"/api/uploads/{u['upload_id']}").json()["status"] == "needs_array"

    upload(client, make_archive(name="known.zip", serial="555"))
    array_id = client.get("/api/arrays").json()[0]["id"]
    [u2] = upload(client, no_meta, array_id=str(array_id))["uploads"]
    detail = client.get(f"/api/uploads/{u2['upload_id']}").json()
    assert detail["status"] == "done" and detail["array_id"] == array_id


def test_recover_after_restart(tmp_path: Path, day1_archive: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    settings.data_dir.mkdir(parents=True)
    db = Database(settings.db_file)
    service = UploadService(db, settings)  # not started: jobs stay queued
    body = service.submit([(day1_archive.name, day1_archive.open("rb"))])
    lost = service.submit([("lost.zip", (tmp_path / "x").open("wb+"))])
    lost_id = lost["uploads"][0]["upload_id"]
    for f in settings.incoming_dir.glob(f"{lost_id}-*"):
        f.unlink()
    db.close()

    with TestClient(create_app(settings)) as client:
        client.app.state.uploads.wait_idle()
        ok = client.get(f"/api/uploads/{body['uploads'][0]['upload_id']}").json()
        gone = client.get(f"/api/uploads/{lost_id}").json()
    assert ok["status"] == "done"
    assert gone["status"] == "failed" and "restart" in gone["error"]


def test_partial_upload_keeps_data_and_can_be_completed(client, day1_archive, monkeypatch) -> None:
    """A failure after the first committed flush: the upload is 'partial' with the points it
    kept, the array shows its data, and uploading the same file again completes it."""
    import functools

    import app.ingest.loader as loader
    import app.services.uploads as uploads

    real, calls = loader.load_csv, {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 5:
            raise RuntimeError("disk full")
        return real(*a, **kw)

    monkeypatch.setattr(loader, "load_csv", flaky)
    monkeypatch.setattr(
        uploads, "IngestOptions", functools.partial(uploads.IngestOptions, flush_rows=1)
    )
    [u] = upload(client, day1_archive)["uploads"]
    detail = client.get(f"/api/uploads/{u['upload_id']}").json()
    assert detail["status"] == "partial"
    assert 0 < detail["points"] < 90
    assert "disk full" in detail["error"] and "upload the file again" in detail["error"]
    [array] = client.get("/api/arrays").json()
    assert array["uploads"] == 1 and array["data_from"]

    monkeypatch.setattr(loader, "load_csv", real)
    [again] = upload(client, day1_archive)["uploads"]
    assert again["status"] == "queued"  # a partial upload is not a duplicate
    done = client.get(f"/api/uploads/{again['upload_id']}").json()
    assert done["status"] == "done" and done["points"] == 90
    with client.app.state.db.read() as cur:
        assert cur.execute("SELECT count(*) FROM metrics").fetchone()[0] == 90
