from datetime import datetime
from pathlib import Path

import duckdb

from app.db.connection import Database
from app.db.migrations import MIGRATIONS
from tests.test_ingest import _ingest

HOURLY = "SELECT series_id, hour, v_avg, v_min, v_max, n FROM metrics_hourly ORDER BY ALL"
FROM_RAW = """
    SELECT series_id, date_trunc('hour', ts), avg(value), min(value), max(value), count(*)
    FROM metrics GROUP BY ALL ORDER BY ALL
"""


def _rows(db: Database, sql: str) -> list[tuple]:
    with db.read() as cur:
        return cur.execute(sql).fetchall()


def _hour(db: Database, category: str, metric: str, obj: str, hour: datetime) -> tuple:
    with db.read() as cur:
        return cur.execute(
            "SELECT v_avg, v_min, v_max, n FROM metrics_hourly h "
            "JOIN series s ON s.id = h.series_id "
            "WHERE s.category = ? AND s.metric = ? AND s.object_id = ? AND h.hour = ?",
            [category, metric, obj, hour],
        ).fetchone()


def test_rollup_built_at_ingest(day1_archive, tmp_path) -> None:
    db = Database(":memory:")
    _ingest(db, day1_archive, tmp_path)
    assert _rows(db, HOURLY) == _rows(db, FROM_RAW)
    # 23:57-23:59 = 20, 21, 22; 00:00-00:01 = 23, 24
    wp = ("Cache", "Write_Pending_Rate", "Storage System")
    assert _hour(db, *wp, datetime(2026, 11, 10, 23)) == (21.0, 20.0, 22.0, 3)
    assert _hour(db, *wp, datetime(2026, 11, 11, 0)) == (23.5, 23.0, 24.0, 2)


def test_rollup_follows_overlapping_uploads(day1_archive, day2_archive, tmp_path) -> None:
    """Day 2 overlaps day 1 at 00:00-00:01 and wins there; the 00:00 hour is recomputed."""
    db = Database(":memory:")
    _ingest(db, day1_archive, tmp_path)
    _ingest(db, day2_archive, tmp_path)
    assert _rows(db, HOURLY) == _rows(db, FROM_RAW)
    wp = ("Cache", "Write_Pending_Rate", "Storage System")
    assert _hour(db, *wp, datetime(2026, 11, 11, 0)) == (42.0, 40.0, 44.0, 5)


def test_rollup_out_of_order_and_reupload(day1_archive, day2_archive, tmp_path) -> None:
    """Raw rows depend on upload order (the newer upload wins its range); rollups always match."""
    db = Database(":memory:")
    _ingest(db, day2_archive, tmp_path)
    _ingest(db, day1_archive, tmp_path)
    assert _rows(db, HOURLY) == _rows(db, FROM_RAW)
    before = _rows(db, HOURLY)
    _ingest(db, day1_archive, tmp_path)  # re-upload changes nothing
    assert _rows(db, HOURLY) == before


def test_rollup_kept_where_raw_is_gone(day1_archive, day2_archive, tmp_path) -> None:
    """Raw rows of an hour removed by retention: a later upload that only touches the edge of
    that hour must not wipe its rollup."""
    db = Database(":memory:")
    _ingest(db, day1_archive, tmp_path)
    with db.transaction() as cur:
        cur.execute("DELETE FROM metrics")
    before = _rows(db, HOURLY)
    _ingest(db, day2_archive, tmp_path)
    wp = ("Cache", "Write_Pending_Rate", "Storage System")
    assert _hour(db, *wp, datetime(2026, 11, 10, 23)) == (21.0, 20.0, 22.0, 3)
    assert len(_rows(db, HOURLY)) >= len(before)


def test_migration_backfills_hourly(tmp_path: Path) -> None:
    path = tmp_path / "v4.duckdb"
    conn = duckdb.connect(str(path))
    conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    for i, script in enumerate(MIGRATIONS[:4], start=1):
        conn.execute(script)
        conn.execute("INSERT INTO schema_version VALUES (?)", [i])
    conn.execute(
        "INSERT INTO metrics VALUES (1, '2026-11-10 10:00', 1), (1, '2026-11-10 10:30', 3), "
        "(1, '2026-11-10 11:00', 5)"
    )
    conn.close()
    db = Database(path)
    assert _rows(db, HOURLY) == [
        (1, datetime(2026, 11, 10, 10), 2.0, 1.0, 3.0, 2),
        (1, datetime(2026, 11, 10, 11), 5.0, 5.0, 5.0, 1),
    ]
    db.close()
