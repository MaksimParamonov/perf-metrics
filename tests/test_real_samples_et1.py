"""Regression checks on the real ET1 exports in example/export_tool/ (git-ignored, never
committed; PM_EXAMPLES_DIR overrides the folder). Run with `uv run pytest -m slow`.

Both archives are ingested once with the default settings;
then every imported category gets random spot-checks of stored values against the source CSV.
"""

import random
from pathlib import Path

import pytest

from app.config import Settings
from app.db.connection import Database
from app.ingest.archive import Limits
from app.ingest.et1_archive import Et1Archive
from app.ingest.loader import IngestOptions, ingest_archive
from app.ingest.parsers.et1_csv import map_file
from tests.conftest import ET1_EXAMPLES

pytestmark = pytest.mark.slow

LIMITS = Limits(max_total_bytes=8192 * 1024 * 1024, max_entries=20000)
# Categories the default settings import; an archive need not contain all of them.
IMPORTED = {"LDEVEachOfCU", "PG", "PhyMPU", "PhyPG", "PhyProc", "Port", "RemoteCopy",
            "UniversalReplicator", "URJNL"}  # fmt: skip
SKIP_WARNING = "categories skipped by configuration: "
SPOT_CHECKS = 3

if not ET1_EXAMPLES:
    pytest.skip("real ET1 archives not present in example/export_tool/", allow_module_level=True)


@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("real_et1")
    db = Database(tmp / "real.duckdb", Settings().duckdb_memory_limit)
    opts = IngestOptions(limits=LIMITS, et1_skip_categories=Settings().et1_skipped_categories)
    results = [ingest_archive(db, a, tmp / "work", opts) for a in ET1_EXAMPLES]
    yield {"db": db, "results": results, "tmp": tmp}
    db.close()


def _q(db: Database, sql: str, params=None) -> list[tuple]:
    with db.read() as cur:
        return cur.execute(sql, params or []).fetchall()


def test_one_array_default_categories(loaded) -> None:
    db = loaded["db"]
    assert {r.source for r in loaded["results"]} == {"et1"}
    assert len({r.array_id for r in loaded["results"]}) == 1
    loaded_categories = {r[0] for r in _q(db, "SELECT DISTINCT category FROM series")}
    assert loaded_categories and loaded_categories <= IMPORTED
    skipped = Settings().et1_skipped_categories
    for r in loaded["results"]:
        for _, msg in r.warnings:
            if msg.startswith(SKIP_WARNING):
                assert set(msg.removeprefix(SKIP_WARNING).split(", ")) <= skipped, msg


def test_no_duplicates_and_no_negatives(loaded) -> None:
    db = loaded["db"]
    dups = (
        "SELECT count(*) FROM (SELECT series_id, ts FROM metrics GROUP BY ALL HAVING count(*) > 1)"
    )
    assert _q(db, dups) == [(0,)]
    assert _q(db, "SELECT count(*) FROM metrics WHERE value < 0") == [(0,)]


def test_sampling_per_series(loaded) -> None:
    rows = dict(
        _q(
            loaded["db"],
            "SELECT metric, min(interval_sec) FROM series WHERE category = 'PhyProc' GROUP BY 1",
        )
    )
    assert set(rows) == {"PHY_Long_MP", "PHY_Short_MP"}
    assert rows["PHY_Long_MP"] > rows["PHY_Short_MP"]


def test_mpu_is_mean_of_its_cores(loaded) -> None:
    """PhyProc/MPU (computed at ingest) = mean of the MPU's cores under PhyProc/MP."""
    db = loaded["db"]
    mpus = _q(
        db,
        "SELECT DISTINCT object_id FROM series WHERE category = 'PhyProc' AND subcategory = 'MPU'",
    )
    cores = _q(
        db,
        "SELECT DISTINCT split_part(object_id, '.', 1) FROM series "
        "WHERE category = 'PhyProc' AND subcategory = 'MP'",
    )
    assert mpus and sorted(mpus) == sorted(cores)
    off = _q(
        db,
        """
        WITH v AS (
            SELECT s.subcategory AS sub, s.metric, split_part(s.object_id, '.', 1) AS mpu, m.ts,
                   m.value
            FROM metrics m JOIN series s ON s.id = m.series_id WHERE s.category = 'PhyProc'
        )
        SELECT count(*), max(abs(a.value - c.mean)) FROM v a JOIN (
            SELECT metric, mpu, ts, avg(value) AS mean FROM v WHERE sub = 'MP' GROUP BY ALL
        ) c USING (metric, mpu, ts) WHERE a.sub = 'MPU'
        """,
    )
    n, worst = off[0]
    assert n > 0 and worst < 1e-9


def test_ldev_objects(loaded) -> None:
    db = loaded["db"]
    rows = _q(
        db,
        "SELECT count(DISTINCT metric), count(DISTINCT object_id) FROM series "
        "WHERE category = 'LDEVEachOfCU'",
    )
    n_metrics, n_ldevs = rows[0]
    assert n_ldevs > 0
    assert 0 < n_metrics <= 27  # 27 files; metrics whose every value is negative never appear


def test_units(loaded) -> None:
    units = dict(_q(loaded["db"], "SELECT metric, unit FROM metric_catalog WHERE source = 'et1'"))
    assert units["LDEV_Response"] == "ms"
    assert units["LDEV_TransRate"] == "KB/s"
    assert units["Port_IOPS"] == "IOPS"
    assert units["PHY_Short_MP"] == "%"
    assert units["Write Transfer"] == "KB/s"


def _cell(archive: Path, tmp: Path, category: str, metric: str, obj: str, ts) -> float | None:
    """The source cell for (metric, object, ts), read with the app's own container walker."""
    want = ts.strftime("%Y/%m/%d %H:%M")
    reader = Et1Archive(archive, tmp / "cells", LIMITS, include=lambda c: c == category)
    for f in reader:
        fmap, _ = map_file(f.category, f.group, f.stem)
        if fmap.metric != metric and not fmap.system:
            continue
        col = obj.split("/", 1)[1] if fmap.prefix else obj
        if fmap.prefix and not obj.startswith(fmap.prefix + "/"):
            continue
        header: list[str] = []
        for line in f.path.read_text(encoding="ascii", errors="replace").splitlines()[6:]:
            cells = line.split(",")
            if line.startswith('"No.","time"'):
                header = [c.strip('"') for c in cells]
                if fmap.system:
                    header = [h.split("(")[0].strip() for h in header]
                continue
            key = metric if fmap.system else col
            if cells[1].strip('"') == want and key in header:
                return float(cells[header.index(key)])
    return None


@pytest.mark.parametrize("category", sorted(IMPORTED))
def test_spot_check(loaded, category: str) -> None:
    db, tmp = loaded["db"], loaded["tmp"]
    if not _q(db, "SELECT 1 FROM series WHERE category = ? LIMIT 1", [category]):
        pytest.skip(f"{category} not in the sample archives")
    sql = (
        "SELECT s.metric, s.object_id, m.ts, m.value FROM metrics m "
        "JOIN series s ON s.id = m.series_id WHERE s.category = ? AND m.value {} 0 "
        "AND s.subcategory <> 'MPU' "  # computed per-MPU means are not in any file
        "ORDER BY hash(s.id, m.ts) LIMIT 50"
    )
    # Prefer non-zero values; fall back to zeros for a category that has no others.
    rows = _q(db, sql.format(">"), [category]) or _q(db, sql.format(">="), [category])
    assert rows
    random.seed(category)
    for metric, obj, ts, value in random.sample(rows, min(SPOT_CHECKS, len(rows))):
        found = [_cell(a, tmp, category, metric, obj, ts) for a in ET1_EXAMPLES]
        assert value in found, (category, metric, obj, ts, value, found)
