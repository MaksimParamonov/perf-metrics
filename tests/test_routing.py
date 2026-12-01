"""Query routing between raw samples and hourly rollups."""

from datetime import datetime

import pytest

from app.db.connection import Database
from app.services import query
from tests.test_ingest import _ingest

WP = query.SeriesKey("Cache", "StorageSystem", "Write_Pending_Rate")
FROM, TO = datetime(2026, 11, 10, 23, 57), datetime(2026, 11, 11, 0, 4)


@pytest.fixture
def db(day1_archive, day2_archive, tmp_path) -> Database:
    db = Database(":memory:")
    _ingest(db, day1_archive, tmp_path)
    _ingest(db, day2_archive, tmp_path)
    return db


def _drop_raw_before(db: Database, ts: datetime) -> None:
    with db.transaction() as cur:
        cur.execute("DELETE FROM metrics WHERE ts < ?", [ts])


def _points(body: dict) -> list:
    [s] = body["series"]
    return s["points"]


def test_raw_only_while_raw_exists(db) -> None:
    body = query.series(db, 1, WP, ["Storage System"], FROM, TO)
    assert body["resolution"] == [
        {"from": "2026-11-10T23:57:00", "to": "2026-11-11T00:05:00", "sec": 60, "tier": "raw"}
    ]
    assert _points(body)[0] == ["2026-11-10T23:57:00", 20.0]


def test_hourly_fills_where_raw_was_removed(db) -> None:
    _drop_raw_before(db, datetime(2026, 11, 11))
    body = query.series(db, 1, WP, ["Storage System"], FROM, TO)
    pts = _points(body)
    # 23:00 hour from the rollup (20, 21, 22), then minutes from raw; one continuous line.
    assert pts[0] == ["2026-11-10T23:00:00", 21.0]
    assert pts[1] == ["2026-11-11T00:00:00", 40.0]
    assert all(v is not None for _, v in pts)
    assert [r["tier"] for r in body["resolution"]] == ["hourly", "raw"]
    assert body["resolution"][0]["sec"] == 3600


def test_long_range_reads_hourly(db) -> None:
    body = query.series(
        db, 1, WP, ["Storage System"], datetime(2026, 11, 10), datetime(2026, 11, 12), "max", 20
    )
    assert body["bucket_sec"] >= 3600
    assert [r["tier"] for r in body["resolution"]] == ["hourly"]
    # 3 h buckets: 21:00 holds hour 23 (max 22); 00:00 holds hour 0 (max 44).
    assert _points(body) == [["2026-11-10T21:00:00", 22.0], ["2026-11-11T00:00:00", 44.0]]


def test_hourly_avg_is_sample_weighted(db) -> None:
    body = query.series(
        db, 1, WP, ["Storage System"], datetime(2026, 11, 8), datetime(2026, 11, 15), "avg", 2
    )
    assert body["bucket_sec"] == 7 * 86400
    [(_, v)] = _points(body)  # one bucket: (20+21+22 + 40+41+42+43+44) / 8
    assert v == pytest.approx(273 / 8, abs=1e-3)


def test_object_values_cover_removed_raw(db) -> None:
    before = query.object_values(db, 1, WP, FROM, TO, "avg")
    _drop_raw_before(db, datetime(2026, 11, 11))
    after = query.object_values(db, 1, WP, FROM, TO, "avg")
    assert before == after == {"Storage System": pytest.approx(273 / 8, abs=1e-3)}
    assert query.object_values(db, 1, WP, FROM, TO, "max") == {"Storage System": 44.0}


def test_derived_metric_from_hourly(tmp_path, make_archive) -> None:
    db = Database(":memory:")
    _ingest(db, make_archive("export_blocksize"), tmp_path)
    key = query.SeriesKey("Port", "Target", "Block_Size")
    with db.read() as cur:
        lo, hi = cur.execute("SELECT min(ts), max(ts) FROM metrics").fetchone()
        obj = cur.execute(
            "SELECT object_id FROM series WHERE category = 'Port' AND subcategory = 'Target' "
            "ORDER BY object_id LIMIT 1"
        ).fetchone()[0]
    raw = query.object_values(db, 1, key, lo, hi, "avg")[obj]
    _drop_raw_before(db, datetime(2100, 1, 1))  # everything now comes from rollups
    assert query.object_values(db, 1, key, lo, hi, "avg")[obj] == pytest.approx(raw, abs=1e-3)
    body = query.series(db, 1, key, [obj], lo, hi)
    assert {r["tier"] for r in body["resolution"]} == {"hourly"}
