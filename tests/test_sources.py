"""Schema v6: `source` in the series identity, per-series sampling,
and the upgrade of a v5 (ET2-only) database."""

from datetime import datetime
from pathlib import Path

import duckdb
import pytest

from app.db.connection import Database
from app.db.migrations import MIGRATIONS, current_version
from app.ingest.archive import Limits
from app.ingest.loader import IngestOptions, ingest_archive
from app.services import deletion, query

LIMITS = Limits(max_total_bytes=10**8, max_entries=1000)
START, END = datetime(2026, 1, 1), datetime(2027, 1, 1)


def _ingest(db: Database, archive: Path, tmp_path: Path):
    opts = IngestOptions(limits=LIMITS, skip_categories=frozenset({"LU"}))
    return ingest_archive(db, archive, tmp_path / "work", opts)


def _one(db: Database, sql: str, params=None):
    with db.read() as cur:
        return cur.execute(sql, params or []).fetchone()


def _copy_as_et1(db: Database, category: str, metric: str, scale: float = 10.0) -> None:
    """Duplicate an ET2 metric as an ET1 one (same names), values × scale, 15-min sampling."""
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO series (array_id, source, category, subcategory, metric, object_id, "
            "interval_sec) SELECT array_id, 'et1', category, subcategory, metric, object_id, 900 "
            "FROM series WHERE source = 'et2' AND category = ? AND metric = ?",
            [category, metric],
        )
        cur.execute(
            """
            INSERT INTO metrics
            SELECT n.id, m.ts, m.value * ? FROM metrics m
            JOIN series o ON o.id = m.series_id AND o.source = 'et2'
            JOIN series n ON n.source = 'et1' AND n.array_id = o.array_id
                 AND n.category = o.category AND n.subcategory = o.subcategory
                 AND n.metric = o.metric AND n.object_id = o.object_id
            WHERE o.category = ? AND o.metric = ?
            """,
            [scale, category, metric],
        )
        cur.execute(
            "INSERT INTO metrics_hourly SELECT m.series_id, date_trunc('hour', m.ts), "
            "avg(m.value), "
            "min(m.value), max(m.value), count(*) FROM metrics m JOIN series s "
            "ON s.id = m.series_id WHERE s.source = 'et1' GROUP BY ALL"
        )


def test_upgrade_v5_keeps_data(tmp_path: Path) -> None:
    """A v5 database (ET2 only) keeps ids, rows and overrides; everything becomes `et2`."""
    path = tmp_path / "v5.duckdb"
    conn = duckdb.connect(str(path))
    conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    for v, script in enumerate(MIGRATIONS[:5], start=1):
        conn.execute(script)
        conn.execute("INSERT INTO schema_version VALUES (?)", [v])
    conn.execute("INSERT INTO arrays (serial, model) VALUES ('111', 'B85'), ('222', 'B28')")
    conn.execute(
        "INSERT INTO uploads (array_id, filename, sha256, status, interval_sec) VALUES "
        "(1, 'a.zip', 'x', 'done', 60), (1, 'b.zip', 'y', 'done', 300), "
        "(2, 'c.zip', 'z', 'done', 300)"
    )
    conn.execute(
        "INSERT INTO series (array_id, category, subcategory, metric, object_id) VALUES "
        "(1, 'Port', 'Target', 'Total_IOPS', 'CL1-A'), (1, 'LDEV', '', 'Read_IOPS', '00:00:01'), "
        "(2, 'Port', 'Target', 'Total_IOPS', 'CL1-A')"
    )
    conn.execute(
        "INSERT INTO metrics SELECT id, TIMESTAMP '2026-11-24 10:00' + INTERVAL (i) MINUTE, i "
        "FROM series, range(10) t(i)"
    )
    conn.execute(MIGRATIONS[4].split("-- Backfill from the raw data already loaded.")[1])
    conn.execute(
        "INSERT INTO metric_catalog VALUES ('LDEV', 'Read_Response_Time', 'ms', 'µs', 0.001)"
    )
    conn.execute("INSERT INTO metric_visibility VALUES ('Port', 'Target', 'Total_IOPS', false)")
    before = {
        t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        for t in ("series", "metrics", "metrics_hourly", "uploads", "metric_catalog")
    }
    ids = conn.execute("SELECT id, metric, object_id FROM series ORDER BY id").fetchall()
    conn.close()

    db = Database(path)
    with db.read() as cur:
        assert current_version(cur) == len(MIGRATIONS)
        for table, n in before.items():
            assert cur.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == n, table
        assert cur.execute("SELECT id, metric, object_id FROM series ORDER BY id").fetchall() == ids
        # Every metrics row still finds its series.
        assert (
            cur.execute(
                "SELECT count(*) FROM metrics m LEFT JOIN series s ON s.id = m.series_id "
                "WHERE s.id IS NULL"
            ).fetchone()[0]
            == 0
        )
        for table in ("series", "uploads", "metric_catalog", "metric_visibility"):
            assert cur.execute(f"SELECT DISTINCT source FROM {table}").fetchall() == [("et2",)]
        # Interval backfilled from the array's smallest upload interval.
        assert cur.execute(
            "SELECT array_id, min(interval_sec), max(interval_sec) FROM series "
            "GROUP BY 1 ORDER BY 1"
        ).fetchall() == [(1, 60, 60), (2, 300, 300)]
        # The sequence continues after the kept ids.
        new_id = cur.execute(
            "INSERT INTO series (array_id, category, metric, object_id) "
            "VALUES (1, 'MPU', 'Utilization_Rate', 'MPU-010') RETURNING id"
        ).fetchone()[0]
        assert new_id > max(i for i, _, _ in ids)
    db.close()


def test_series_key_includes_source() -> None:
    """The same names from both tools are two series; a second ET1 copy is rejected."""
    db = Database(":memory:")
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO series (array_id, source, category, subcategory, metric, object_id) "
            "VALUES (1, 'et1', 'Port', '', 'Port_IOPS', 'CL1-A'), "
            "(1, 'et2', 'Port', '', 'Port_IOPS', 'CL1-A')"
        )
    with pytest.raises(Exception, match="(?i)constraint"), db.transaction() as cur:
        cur.execute(
            "INSERT INTO series (array_id, source, category, subcategory, metric, object_id) "
            "VALUES (1, 'et1', 'Port', '', 'Port_IOPS', 'CL1-A')"
        )


def test_ingest_sets_source_and_interval(day1_archive: Path, tmp_path: Path) -> None:
    db = Database(":memory:")
    res = _ingest(db, day1_archive, tmp_path)
    assert res.source == "et2"
    assert _one(db, "SELECT DISTINCT source, interval_sec FROM series") == ("et2", 60)
    assert _one(db, "SELECT DISTINCT source FROM metric_catalog") == ("et2",)


def test_queries_never_mix_sources(day1_archive: Path, tmp_path: Path) -> None:
    db = Database(":memory:")
    res = _ingest(db, day1_archive, tmp_path)
    aid = res.array_id
    _copy_as_et1(db, "LDEV", "Read_IOPS")

    assert {c["category"] for c in query.categories(db, aid, "et1")} == {"LDEV"}
    assert "Cache" in {c["category"] for c in query.categories(db, aid)}
    assert [m["metric"] for m in query.metrics(db, aid, "LDEV", source="et1")] == ["Read_IOPS"]

    def names(**kw) -> list[str]:
        page = query.objects(db, aid, "LDEV", "DP", metric="Read_IOPS", **kw)
        return [o["object"] for o in page["objects"]]

    objs = names()
    assert objs and objs == names(source="et1")
    et2 = query.series(db, aid, query.SeriesKey("LDEV", "DP", "Read_IOPS"), objs, START, END)
    key1 = query.SeriesKey("LDEV", "DP", "Read_IOPS", "et1")
    et1 = query.series(db, aid, key1, objs, START, END)
    # Same timestamps, values ×10: the two sources were never merged into one series.
    for a, b in zip(et2["series"], et1["series"], strict=True):
        va = [v for _, v in a["points"] if v is not None]
        vb = [v for _, v in b["points"] if v is not None]
        assert va and vb == [round(v * 10, 3) for v in va]
    # Each source reports its own sampling.
    assert et2["interval_sec"] == 60
    assert et1["interval_sec"] == 900


def test_delete_upload_keeps_other_source(day1_archive: Path, tmp_path: Path) -> None:
    db = Database(":memory:")
    res = _ingest(db, day1_archive, tmp_path)
    _copy_as_et1(db, "LDEV", "Read_IOPS")
    et1_rows = _one(
        db,
        "SELECT count(*) FROM metrics m JOIN series s ON s.id = m.series_id WHERE s.source = 'et1'",
    )[0]
    assert et1_rows > 0
    with db.transaction() as cur:
        upload_id = cur.execute(
            "INSERT INTO uploads (array_id, filename, sha256, status, source, period_from, "
            "period_to) VALUES (?, 'a.zip', 'x', 'done', 'et2', ?, ?) RETURNING id",
            [res.array_id, res.period_from, res.period_to],
        ).fetchone()[0]

    deletion.delete_upload(db, upload_id)

    assert _one(db, "SELECT count(*) FROM series WHERE source = 'et2'")[0] == 0
    assert (
        _one(
            db,
            "SELECT count(*) FROM metrics m JOIN series s ON s.id = m.series_id "
            "WHERE s.source = 'et1'",
        )[0]
        == et1_rows
    )
