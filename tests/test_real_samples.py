"""Regression checks on the real ET2 exports in example/ or example/export_tool2/ (git-ignored,
never committed; PM_EXAMPLES_DIR overrides the folder).

Run with `uv run pytest -m slow`; skipped when the archives are absent. Both archives are
ingested once (~40 s); each category then gets random spot-checks of stored values against
the source CSV, in display units.
"""

import csv
import io
import random
from pathlib import Path

import pytest

from app.config import Settings
from app.db.connection import Database
from app.ingest.archive import ExportArchive, Limits
from app.ingest.loader import IngestOptions, ingest_archive
from app.services.query import unit_of
from tests.conftest import ET2_EXAMPLES

pytestmark = pytest.mark.slow

ARCHIVES = ET2_EXAMPLES
LIMITS = Limits(max_total_bytes=8192 * 1024 * 1024, max_entries=20000)
SPOT_CHECKS = 3

if not ARCHIVES:
    pytest.skip("real sample archives not present in example/", allow_module_level=True)


@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("real")
    db = Database(tmp / "real.duckdb", Settings().duckdb_memory_limit)
    opts = IngestOptions(limits=LIMITS, skip_categories=frozenset({"LU"}))
    results = [ingest_archive(db, a, tmp / "work", opts) for a in ARCHIVES]
    yield {"db": db, "results": results, "tmp": tmp}
    db.close()


def _csv_rows(archive: Path, parts: tuple[str, ...], tmp: Path) -> list[list[str]]:
    for member in ExportArchive(archive, tmp / "csv", LIMITS, include=lambda p: p == parts):
        text = member.path.read_text(encoding="utf-8-sig")
        return list(csv.reader(io.StringIO(text)))[1:]
    return []


def _metric_files(db: Database, category: str) -> list[tuple[str, str]]:
    with db.read() as cur:
        return cur.execute(
            "SELECT DISTINCT subcategory, metric FROM series WHERE category = ? ORDER BY ALL",
            [category],
        ).fetchall()


def _stored(db: Database, category: str, sub: str, metric: str, obj: str, ts: str):
    with db.read() as cur:
        row = cur.execute(
            """
            SELECT m.value FROM metrics m JOIN series s ON s.id = m.series_id
            WHERE s.category = ? AND s.subcategory = ? AND s.metric = ? AND s.object_id = ?
              AND m.ts = strptime(?, '%Y/%m/%d %H:%M')
            """,
            [category, sub, metric, obj, ts],
        ).fetchone()
    return None if row is None else row[0]


def test_ingest_warnings_and_no_duplicates(loaded) -> None:
    for res in loaded["results"]:
        messages = {msg for _, msg in res.warnings}
        assert messages <= {"categories skipped by configuration: LU"}, messages
        assert res.points > 10_000_000
    with loaded["db"].read() as cur:
        total, distinct = cur.execute(
            "SELECT count(*), count(DISTINCT (series_id, ts)) FROM metrics"
        ).fetchone()
    assert total == distinct  # overlapping archives: range replace leaves no duplicates


@pytest.mark.parametrize(
    "category",
    ["AccessPath", "BackendPort", "Cache", "LDEV", "MPU", "ParityGroup", "Port", "PortError"],
)
def test_spot_check_values(loaded, category: str) -> None:
    """Random (metric, object, minute) values from the newest archive match the DB."""
    db, tmp = loaded["db"], loaded["tmp"]
    files = _metric_files(db, category)
    assert files, f"no data loaded for {category}"
    rng = random.Random(f"spot-{category}")
    archive = ARCHIVES[-1]  # the newest wins where archives overlap (range replace)
    # Up to SPOT_CHECKS metric files with data; files are reused if the category has fewer.
    sources = []
    for sub, metric in rng.sample(files, len(files)):
        parts = (category, sub, metric) if sub else (category, metric)
        rows = [r for r in _csv_rows(archive, parts, tmp) if float(r[3]) >= 0]
        if rows:
            sources.append((sub, metric, parts, rows))
        if len(sources) == SPOT_CHECKS:
            break
    assert sources, f"no valid values in {category}"
    checked = 0
    for i in range(SPOT_CHECKS):
        sub, metric, parts, rows = sources[i % len(sources)]
        date, time, obj, value = rng.choice(rows)
        stored = _stored(db, category, sub, metric, obj.strip(), f"{date} {time}")
        _, factor = unit_of(db, category, metric)
        assert stored is not None, (parts, obj, date, time)
        assert stored * factor == pytest.approx(float(value) * factor), (parts, obj, date, time)
        checked += 1
    assert checked == SPOT_CHECKS
