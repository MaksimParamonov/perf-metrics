from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.config import Settings, get_settings
from app.main import create_app
from tests.test_api import upload
from tests.test_rollup import FROM_RAW, HOURLY


@pytest.fixture
def client(tmp_path: Path, day1_archive: Path, day2_archive: Path, make_archive):
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        upload(c, day1_archive, day2_archive)
        upload(c, make_archive(serial="654321", name="other.zip"))
        c.arrays = {a["serial"]: a["id"] for a in c.get("/api/arrays").json()}
        yield c


def _q(client, sql: str, params=None) -> list[tuple]:
    with client.app.state.db.read() as cur:
        return cur.execute(sql, params or []).fetchall()


def _rows_of(client, array_id: int, table: str = "metrics") -> int:
    return _q(
        client,
        f"SELECT count(*) FROM {table} WHERE series_id IN "
        "(SELECT id FROM series WHERE array_id = ?)",
        [array_id],
    )[0][0]


def test_delete_array(client) -> None:
    a, b = client.arrays["123456"], client.arrays["654321"]
    other_raw = _rows_of(client, b)
    client.put(f"/api/arrays/{a}/port-settings", json={"default_type": "FC", "fc_gbps": 32})
    res = client.delete(f"/api/arrays/{a}")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["raw_rows"] > 0 and body["hourly_rows"] > 0 and body["uploads"] == 2
    assert [x["id"] for x in client.get("/api/arrays").json()] == [b]
    assert client.get(f"/api/arrays/{a}").status_code == 404
    assert _q(client, "SELECT count(*) FROM series WHERE array_id = ?", [a])[0][0] == 0
    assert _q(client, "SELECT count(*) FROM array_port_settings")[0][0] == 0
    assert _rows_of(client, b) == other_raw  # the other array is untouched
    assert client.delete(f"/api/arrays/{a}").status_code == 404


def test_deleted_array_can_be_loaded_again(client, day1_archive) -> None:
    client.delete(f"/api/arrays/{client.arrays['123456']}")
    [u] = upload(client, day1_archive)["uploads"]
    assert u["status"] == "queued"
    assert client.get(f"/api/uploads/{u['upload_id']}").json()["status"] == "done"


def test_delete_upload(client) -> None:
    a = client.arrays["123456"]
    ups = {u["filename"]: u for u in client.get("/api/uploads", params={"array_id": a}).json()}
    day2 = ups["b85_export_data_2.zip"]
    res = client.delete(f"/api/uploads/{day2['upload_id']}")
    assert res.status_code == 200, res.text
    # day 2 covered 00:00-00:04, so only day 1's minutes before midnight are left
    assert _q(
        client,
        "SELECT max(ts) FROM metrics WHERE series_id IN (SELECT id FROM series WHERE array_id = ?)",
        [a],
    )[0][0] < datetime(2026, 11, 11)
    assert _q(client, HOURLY) == _q(client, FROM_RAW)  # rollups follow, the edge hour too
    detail = client.get(f"/api/uploads/{day2['upload_id']}").json()
    assert detail["status"] == "deleted" and detail["error"] == "data deleted by user"
    assert client.delete(f"/api/uploads/{day2['upload_id']}").status_code == 409
    assert client.delete("/api/uploads/9999").status_code == 404


def test_purge_before_date_one_array(client) -> None:
    a, b = client.arrays["123456"], client.arrays["654321"]
    other = _rows_of(client, b, "metrics_hourly")
    res = client.post("/api/admin/purge", json={"before": "2026-11-11", "array_id": a})
    assert res.status_code == 200, res.text
    assert res.json()["hourly_rows"] > 0
    assert _q(
        client,
        "SELECT min(hour) FROM metrics_hourly WHERE series_id IN "
        "(SELECT id FROM series WHERE array_id = ?)",
        [a],
    )[0][0] == datetime(2026, 11, 11)
    assert _rows_of(client, b, "metrics_hourly") == other
    arr = client.get(f"/api/arrays/{a}").json()
    assert arr["data_from"] == "2026-11-11T00:00:00"
    assert (
        client.post("/api/admin/purge", json={"before": "2026-11-11", "array_id": 99}).status_code
        == 404
    )


def test_purge_all_arrays(client) -> None:
    res = client.post("/api/admin/purge", json={"before": "2030-01-01"}).json()
    assert res["uploads"] == 3 and res["series"] > 0
    assert _q(client, "SELECT count(*) FROM metrics")[0][0] == 0
    assert _q(client, "SELECT count(*) FROM metrics_hourly")[0][0] == 0
    assert all(a["uploads"] == 0 for a in client.get("/api/arrays").json())


def test_array_page_has_delete_controls(client) -> None:
    html = client.get("/").text
    assert "data-delete-array" in html and 'id="purge-before"' in html


def test_cli_delete_commands(tmp_path, day1_archive, make_archive, monkeypatch, capsys) -> None:
    monkeypatch.setenv("PM_DATA_DIR", str(tmp_path / "cli-data"))
    get_settings.cache_clear()
    try:
        other = make_archive(serial="654321", name="other.zip")
        assert cli.main(["import", str(day1_archive), str(other)]) == 0
        assert cli.main(["stats"]) == 0
        out = capsys.readouterr().out
        assert "upload 1: b85_export_data_1.zip" in out

        assert cli.main(["delete-array", "1"]) == 2  # no --yes: refused, nothing deleted
        assert "--yes" in capsys.readouterr().err
        assert cli.main(["delete-array", "1", "--yes"]) == 0
        assert "Removed:" in capsys.readouterr().out
        assert cli.main(["delete-array", "1", "--yes"]) == 1

        assert cli.main(["purge", "--before", "2030-01-01", "--array", "2", "--yes"]) == 0
        assert "1 uploads" in capsys.readouterr().out
        assert cli.main(["delete-upload", "2", "--yes"]) == 1  # already deleted: nothing left
        assert cli.main(["stats"]) == 0
        assert "Raw rows: 0" in capsys.readouterr().out
    finally:
        get_settings.cache_clear()
