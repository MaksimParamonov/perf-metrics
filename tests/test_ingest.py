from datetime import datetime
from pathlib import Path

import pytest

from app.db.connection import Database
from app.ingest.archive import ArchiveError, Limits
from app.ingest.loader import IngestOptions, NeedsArray, PartialIngest, ingest_archive

LIMITS = Limits(max_total_bytes=10**8, max_entries=1000)
# Valid points in one fixture day (LU skipped, sentinels dropped):
# Cache 5 objects x 2 metrics x 5 ts = 50; MPU 10; LDEV Read_IOPS 15 + Read_Response_Time 10;
# Port/Target 5.
DAY_POINTS = 90
DAY_NEGATIVE = 10


@pytest.fixture
def db() -> Database:
    return Database(":memory:")


def _opts(**kw) -> IngestOptions:
    kw.setdefault("skip_categories", frozenset({"LU"}))
    return IngestOptions(limits=LIMITS, **kw)


def _ingest(db: Database, archive: Path, tmp_path: Path, **kw):
    return ingest_archive(db, archive, tmp_path / "work", _opts(**kw))


def _count(db: Database, sql: str = "SELECT count(*) FROM metrics", params=None) -> int:
    with db.read() as cur:
        return cur.execute(sql, params or []).fetchone()[0]


def _duplicates(db: Database) -> int:
    return _count(
        db,
        "SELECT count(*) FROM (SELECT series_id, ts FROM metrics GROUP BY ALL HAVING count(*) > 1)",
    )


def _value(db: Database, category: str, metric: str, obj: str, ts: datetime) -> float:
    with db.read() as cur:
        rows = cur.execute(
            "SELECT m.value FROM metrics m JOIN series s ON s.id = m.series_id "
            "WHERE s.category = ? AND s.metric = ? AND s.object_id = ? AND m.ts = ?",
            [category, metric, obj, ts],
        ).fetchall()
    assert len(rows) == 1
    return rows[0][0]


def test_ingest_day1(db, day1_archive, tmp_path) -> None:
    res = _ingest(db, day1_archive, tmp_path)
    assert res.serial == "123456" and res.model == "VSP One B85"
    assert res.points == DAY_POINTS == _count(db)
    assert res.skipped_negative == DAY_NEGATIVE
    assert res.skipped_invalid == 0
    assert res.interval_sec == 60
    assert res.period_from == datetime(2026, 11, 10, 23, 57)
    assert res.period_to == datetime(2026, 11, 11, 0, 1)
    assert any("LU" in msg for _, msg in res.warnings)
    assert _count(db, "SELECT count(*) FROM series WHERE category = 'LU'") == 0
    # Sentinel-only series are not created.
    assert _count(db, "SELECT count(*) FROM series WHERE object_id IN ('CL2-B', '00:01:FF')") == 1
    assert _value(db, "Cache", "Write_Pending_Rate", "Storage System", res.period_from) == 20
    assert not list((tmp_path / "work").iterdir())


def test_metric_catalog_units(db, day1_archive, tmp_path) -> None:
    _ingest(db, day1_archive, tmp_path)
    with db.read() as cur:
        cat = dict(
            cur.execute("SELECT category || '/' || metric, unit FROM metric_catalog").fetchall()
        )
        src = cur.execute(
            "SELECT source_unit, factor FROM metric_catalog WHERE metric = 'Read_Response_Time'"
        ).fetchone()
    assert src == ("µs", 0.001)
    assert cat["LDEV/Read_Response_Time"] == "ms"
    assert cat["Port/Total_Transfer_Rate"] == "KB/s"
    assert cat["Cache/Write_Pending_Rate"] == "%"


def test_reupload_does_not_duplicate(db, day1_archive, tmp_path) -> None:
    _ingest(db, day1_archive, tmp_path)
    series = _count(db, "SELECT count(*) FROM series")
    _ingest(db, day1_archive, tmp_path)
    assert _count(db) == DAY_POINTS
    assert _count(db, "SELECT count(*) FROM series") == series


@pytest.mark.parametrize("order", ["day1_first", "day2_first"])
def test_two_days_join(db, day1_archive, day2_archive, tmp_path, order) -> None:
    first, second = (
        (day1_archive, day2_archive) if order == "day1_first" else (day2_archive, day1_archive)
    )
    _ingest(db, first, tmp_path)
    _ingest(db, second, tmp_path)
    assert _duplicates(db) == 0
    with db.read() as cur:
        lo, hi, n_ts = cur.execute(
            "SELECT min(ts), max(ts), count(DISTINCT ts) FROM metrics"
        ).fetchone()
    assert (lo, hi, n_ts) == (datetime(2026, 11, 10, 23, 57), datetime(2026, 11, 11, 0, 4), 8)
    # Overlap minutes (00:00, 00:01) hold the values of the last upload.
    overlap = datetime(2026, 11, 11, 0, 0)
    expected = 40 if second is day2_archive else 23  # day2 base 40; day1 base 20 + 3rd minute
    assert _value(db, "Cache", "Write_Pending_Rate", "Storage System", overlap) == expected
    # 3 + 5 distinct minutes per series, no double counting of the overlap.
    assert _count(db) == DAY_POINTS * 8 // 5


def test_two_arrays_stay_separate(db, make_archive, tmp_path) -> None:
    a = _ingest(db, make_archive(name="a.zip", serial="111"), tmp_path)
    b = _ingest(db, make_archive(name="b.zip", serial="222"), tmp_path)
    assert a.array_id != b.array_id
    assert _count(db, "SELECT count(*) FROM arrays") == 2
    for aid in (a.array_id, b.array_id):
        n = _count(
            db,
            "SELECT count(*) FROM metrics m JOIN series s ON s.id = m.series_id "
            "WHERE s.array_id = ?",
            [aid],
        )
        assert n == DAY_POINTS


def test_lu_loaded_when_not_skipped(db, day1_archive, tmp_path) -> None:
    res = _ingest(db, day1_archive, tmp_path, skip_categories=frozenset())
    assert res.points == DAY_POINTS + 5
    assert not any("skipped by configuration" in msg for _, msg in res.warnings)


def test_small_flush_batches_same_result(db, day1_archive, day2_archive, tmp_path) -> None:
    _ingest(db, day1_archive, tmp_path, flush_rows=7)
    _ingest(db, day2_archive, tmp_path, flush_rows=7)
    assert _duplicates(db) == 0
    assert _count(db) == DAY_POINTS * 8 // 5


def test_broken_metric_file_is_warning(db, make_archive, tmp_path) -> None:
    def corrupt(rel: str, data: bytes) -> bytes:
        return b"garbage" if rel.endswith("MPU/Utilization_Rate.csv") else data

    res = _ingest(db, make_archive(transform=corrupt), tmp_path)
    assert res.points == DAY_POINTS - 10
    assert any("Utilization_Rate" in src and "unreadable" in msg for src, msg in res.warnings)


def test_unusable_metadata_needs_array(db, make_archive, tmp_path) -> None:
    def drop_meta(rel: str, data: bytes) -> bytes:
        return b"" if rel.endswith("export_metadata.csv") else data

    archive = make_archive(transform=drop_meta)
    with pytest.raises(NeedsArray):
        _ingest(db, archive, tmp_path)
    assert _count(db, "SELECT count(*) FROM arrays") == 0
    first = _ingest(db, make_archive(name="b.zip", serial="777"), tmp_path)
    res = _ingest(db, archive, tmp_path, array_id=first.array_id)
    assert res.array_id == first.array_id and res.serial == "777"
    assert any("unusable metadata" in msg for _, msg in res.warnings)


def test_unsafe_archive_rolls_back(db, tmp_path) -> None:
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(ArchiveError):
        _ingest(db, bad, tmp_path)
    assert _count(db, "SELECT count(*) FROM arrays") == 0


def _fail_on_call(monkeypatch, n: int) -> None:
    import app.ingest.loader as loader

    calls = {"n": 0}
    real = loader.load_csv

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == n:
            raise RuntimeError("disk full")
        return real(*a, **kw)

    monkeypatch.setattr(loader, "load_csv", flaky)


def _hourly(db: Database) -> list[tuple]:
    with db.read() as cur:
        return cur.execute(
            "SELECT s.category, s.subcategory, s.metric, s.object_id, h.hour, round(h.v_avg, 6), "
            "h.v_min, h.v_max, h.n FROM metrics_hourly h JOIN series s ON s.id = h.series_id "
            "ORDER BY ALL"
        ).fetchall()


def test_failure_before_first_commit_keeps_nothing(db, make_archive, tmp_path, monkeypatch):
    _fail_on_call(monkeypatch, 5)
    with pytest.raises(RuntimeError):
        _ingest(db, make_archive(), tmp_path)  # one flush at the end: nothing committed yet
    assert _count(db) == 0
    assert _count(db, "SELECT count(*) FROM arrays") == 0


def test_failure_after_commit_keeps_part_and_reupload_completes(
    db, make_archive, tmp_path, monkeypatch
) -> None:
    """Each flush commits: a failure keeps the committed part with its rollups, and loading
    the same file again gives exactly what a clean load gives."""
    clean = Database(":memory:")
    _ingest(clean, make_archive(), tmp_path)
    _fail_on_call(monkeypatch, 5)
    with pytest.raises(PartialIngest) as info:
        _ingest(db, make_archive(), tmp_path, flush_rows=1)
    kept = _count(db)
    assert 0 < kept < DAY_POINTS
    assert info.value.result.points == kept
    assert "upload the file again" in str(info.value)
    assert _count(db, "SELECT sum(n) FROM metrics_hourly") == kept  # rollups rebuilt
    monkeypatch.undo()
    _ingest(db, make_archive(), tmp_path, flush_rows=1)
    assert _count(db) == DAY_POINTS
    assert _duplicates(db) == 0
    assert _hourly(db) == _hourly(clean)
