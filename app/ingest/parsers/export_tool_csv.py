"""Generic parser for the long-format metric CSV used by every category.

Format: `"Date","Time","ID","<Metric>"`, all fields quoted,
Date `YYYY/MM/DD`, Time `HH:MM`. The whole file is loaded by DuckDB's CSV reader straight
into the staging table (no per-row Python), which is what makes ~16M rows/day feasible.

Rows are staged as-is (value may be NULL or negative); the loader counts and drops
invalid values and no-data sentinels when moving staging → metrics.
"""

import csv
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from app.ingest.registry import MetricFile

STAGING_DDL = """
CREATE TEMP TABLE IF NOT EXISTS staging (
    category    VARCHAR NOT NULL,
    subcategory VARCHAR NOT NULL,
    metric      VARCHAR NOT NULL,
    object_id   VARCHAR,
    ts          TIMESTAMP,
    value       DOUBLE,
    interval_sec INTEGER            -- sampling of the file, when the file states it (ET1)
)
"""

EXPECTED_HEAD = ["Date", "Time", "ID"]


class ParseError(Exception):
    """The file cannot be parsed; skip it with a warning."""


@dataclass
class ParseResult:
    rows: int = 0
    warnings: list[str] = field(default_factory=list)


def read_header(path: Path) -> list[str]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        line = fh.readline()
    if not line.strip():
        return []
    return [c.strip() for c in next(csv.reader([line]))]


def load_csv(cur: duckdb.DuckDBPyConnection, path: Path, mf: MetricFile) -> ParseResult:
    """Append one metric CSV to the `staging` temp table. Raises ParseError if unreadable."""
    result = ParseResult()
    header = read_header(path)
    if not header:
        raise ParseError("empty file")
    if len(header) != 4 or header[:3] != EXPECTED_HEAD:
        raise ParseError(f"unexpected header {header!r}")
    if header[3] != mf.metric:
        result.warnings.append(
            f"metric column {header[3]!r} differs from file name {mf.metric!r}; using file name"
        )
    cur.execute(STAGING_DDL)
    before = cur.execute("SELECT count(*) FROM staging").fetchone()[0]
    try:
        cur.execute(
            """
            INSERT INTO staging
            SELECT ?, ?, ?,
                   trim(ID),
                   try_strptime(Date || ' ' || Time, '%Y/%m/%d %H:%M'),
                   TRY_CAST(trim(V) AS DOUBLE),
                   NULL
            FROM read_csv(?, header = true, auto_detect = false, delim = ',', quote = '"',
                          escape = '"', encoding = 'utf-8',
                          columns = {'Date': 'VARCHAR', 'Time': 'VARCHAR',
                                     'ID': 'VARCHAR', 'V': 'VARCHAR'})
            """,
            [mf.category, mf.subcategory, mf.metric, str(path)],
        )
    except duckdb.Error as exc:
        raise ParseError(f"CSV read error: {exc}") from exc
    result.rows = cur.execute("SELECT count(*) FROM staging").fetchone()[0] - before
    return result
