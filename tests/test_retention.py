import time
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.config import Settings, get_settings
from app.db.connection import Database
from app.main import create_app
from app.services import query, retention
from app.services.arrays import get_array
from tests.test_api import upload
from tests.test_ingest import _count, _ingest

WP = query.SeriesKey("Cache", "StorageSystem", "Write_Pending_Rate")


@pytest.fixture
def db(day1_archive, day2_archive, tmp_path) -> Database:
    db = Database(":memory:")
    _ingest(db, day1_archive, tmp_path)
    _ingest(db, day2_archive, tmp_path)
    with db.transaction() as cur:  # what the upload service records for a done upload
        cur.execute(
            "INSERT INTO uploads (array_id, filename, sha256, status, period_from, period_to, "
            "finished_at) VALUES "
            "(1, 'd1.zip', 'a', 'done', '2026-11-10 23:57', '2026-11-11 00:01', "
            "'2026-11-11 01:00'), "
            "(1, 'd2.zip', 'b', 'done', '2026-11-11 00:00', '2026-11-11 00:04', "
            "'2026-11-12 01:00')"
        )
    return db


def _settings(**kw) -> Settings:
    return Settings(data_dir=Path("unused"), **kw)


def test_cutoffs_count_whole_days_from_today() -> None:
    now = datetime(2026, 12, 1, 15, 30)
    cut = retention.cutoffs(_settings(raw_retention_days=14, hourly_retention_days=0), now)
    assert cut == {"raw": datetime(2026, 11, 17), "hourly": None}
    cut = retention.cutoffs(_settings(raw_retention_days=0, hourly_retention_days=365), now)
    assert cut == {"raw": None, "hourly": datetime(2025, 12, 1)}


def test_nothing_expires_before_its_upload_is_old(db) -> None:
    # Both uploads were loaded within 14 days of 2026-11-25: nothing goes, whatever the data age.
    res = retention.run_cleanup(db, _settings(), now=datetime(2026, 11, 25, 9))
    assert res["raw_rows"] == res["hourly_rows"] == 0


def test_past_period_loaded_recently_is_kept(db) -> None:
    """Retention counts from the upload, not from the data's timestamps."""
    with db.transaction() as cur:
        cur.execute("UPDATE uploads SET finished_at = '2027-12-30 10:00'")
    raw = _count(db)
    res = retention.run_cleanup(db, _settings(), now=datetime(2028, 1, 1))
    assert res["raw_rows"] == res["hourly_rows"] == res["uploads"] == 0
    assert _count(db) == raw


def test_raw_cleanup_keeps_history_in_rollups(db) -> None:
    before = query.object_values(db, 1, WP, datetime(2026, 11, 10), datetime(2026, 11, 12), "avg")
    hourly = _count(db, "SELECT count(*) FROM metrics_hourly")
    # Today 2026-11-26, 14 days: day 1 (loaded 11-11) expired, day 2 (loaded 11-12) is live.
    res = retention.run_cleanup(db, _settings(), now=datetime(2026, 11, 26, 9))
    assert res["cutoffs"]["raw"] == datetime(2026, 11, 12)
    assert res["raw_rows"] > 0 and res["hourly_rows"] == 0
    # Only day 1's minutes that day 2 does not cover are gone.
    assert _count(db, "SELECT count(*) FROM metrics WHERE ts < '2026-11-11'") == 0
    assert _count(db, "SELECT count(*) FROM metrics WHERE ts >= '2026-11-11'") > 0
    assert _count(db, "SELECT count(*) FROM metrics_hourly") == hourly
    after = query.object_values(db, 1, WP, datetime(2026, 11, 10), datetime(2026, 11, 12), "avg")
    assert after == before  # the same period is still shown, now from rollups
    assert get_array(db, 1)["data_from"] == datetime(2026, 11, 10, 23, 57)


def test_hourly_cleanup_keeps_hours_of_live_uploads(db) -> None:
    # hourly 1 day, today 2026-11-13: day 1 (loaded 11-11 01:00) has expired for good, day 2
    # (loaded 11-12 01:00) is live and covers the 00:00 hour of 2026-11-11.
    s = _settings(raw_retention_days=1, hourly_retention_days=1)
    res = retention.run_cleanup(db, s, now=datetime(2026, 11, 13, 8))
    assert res["hourly_rows"] > 0 and res["uploads"] == 1
    assert _count(db, "SELECT count(*) FROM metrics_hourly WHERE hour < '2026-11-11'") == 0
    assert _count(db, "SELECT count(*) FROM metrics_hourly WHERE hour = '2026-11-11'") > 0
    assert _count(db, "SELECT count(*) FROM metrics WHERE ts < '2026-11-11'") == 0
    assert _count(db, "SELECT count(*) FROM uploads WHERE status = 'deleted'") == 1
    assert get_array(db, 1)["data_from"] == datetime(2026, 11, 11)


def test_hourly_cleanup_removes_everything_old(db) -> None:
    res = retention.run_cleanup(db, _settings(), now=datetime(2028, 1, 1))
    assert res["uploads"] == 2 and res["series"] > 0
    assert _count(db) == 0
    assert _count(db, "SELECT count(*) FROM metrics_hourly") == 0
    assert _count(db, "SELECT count(*) FROM series") == 0
    assert _count(db, "SELECT count(*) FROM uploads WHERE status = 'deleted'") == 2
    arr = get_array(db, 1)
    assert arr["uploads"] == 0 and arr["data_from"] is None


def test_zero_keeps_forever(db) -> None:
    s = _settings(raw_retention_days=0, hourly_retention_days=0)
    res = retention.run_cleanup(db, s, now=datetime(2030, 1, 1))
    assert res["raw_rows"] == res["hourly_rows"] == 0
    assert _count(db) > 0


def test_scheduler_runs_at_startup(db) -> None:
    sched = retention.CleanupScheduler(db, _settings(cleanup_interval_hours=24))
    sched.start()
    try:
        for _ in range(100):
            if sched.last:
                break
            time.sleep(0.05)
    finally:
        sched.stop()
    assert sched.last is not None
    assert _count(db) == 0  # fixture data (2026-11) is older than 14 days by now


def test_scheduler_disabled(db) -> None:
    sched = retention.CleanupScheduler(db, _settings(cleanup_interval_hours=0))
    sched.start()
    sched.stop()
    assert sched.last is None and _count(db) > 0


def _age_uploads(client: TestClient, days: int) -> None:
    """Pretend every upload was loaded `days` days ago."""
    with client.app.state.db.transaction() as cur:
        cur.execute(
            "UPDATE uploads SET finished_at = finished_at - to_days(?), "
            "created_at = created_at - to_days(?)",
            [days, days],
        )


def test_api_storage_and_cleanup(tmp_path, day1_archive) -> None:
    settings = Settings(data_dir=tmp_path / "data", hourly_retention_days=1)
    with TestClient(create_app(settings)) as c:
        upload(c, day1_archive)
        info = c.get("/api/admin/storage").json()
        assert info["raw_retention_days"] == 14 and info["hourly_retention_days"] == 1
        assert info["cleanup_interval_hours"] == 0  # tests switch the job off
        assert info["raw_rows"] > 0 and info["db_bytes"] > 0 and info["last_cleanup"] is None
        # Data of 2026-11 loaded just now is kept, however old its timestamps are.
        assert c.post("/api/admin/retention").json()["raw_rows"] == 0
        _age_uploads(c, 3)
        res = c.post("/api/admin/retention").json()
        assert res["raw_rows"] > 0 and res["uploads"] == 1
        assert c.get("/api/admin/storage").json()["last_cleanup"]["uploads"] == 1
        # the data is gone, so the same file can be loaded again
        [u] = upload(c, day1_archive)["uploads"]
        assert u["status"] == "queued"
        assert "Storage" in c.get("/").text


def test_reupload_after_raw_expired(tmp_path, day1_archive) -> None:
    """Hourly data is still there, but the 1-minute data is gone: loading the file again is
    allowed (and brings the 1-minute data back); while the raw data is kept it is a duplicate."""
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        upload(c, day1_archive)
        assert upload(c, day1_archive)["uploads"][0]["status"] == "skipped"
        _age_uploads(c, 20)
        res = c.post("/api/admin/retention").json()
        assert res["raw_rows"] > 0 and res["hourly_rows"] == 0
        [u] = upload(c, day1_archive)["uploads"]
        assert u["status"] == "queued"
        assert c.get("/api/admin/storage").json()["raw_rows"] > 0


def test_cli_retention(tmp_path, day1_archive, monkeypatch, capsys) -> None:
    monkeypatch.setenv("PM_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    try:
        assert cli.main(["import", str(day1_archive)]) == 0
        assert cli.main(["retention"]) == 0
        out = capsys.readouterr().out
        assert "raw     expired for uploads loaded before" in out and "Removed: 0 raw" in out
        assert cli.main(["stats"]) == 0
        assert "Raw rows: 0" not in capsys.readouterr().out  # just loaded: kept
    finally:
        get_settings.cache_clear()
