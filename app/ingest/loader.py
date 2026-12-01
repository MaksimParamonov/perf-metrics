"""Load one export archive into the DB (one transaction per archive).

Flow (see docs/components.md):
1. Read export_metadata first → array (serial, model), sampling.
2. Stream metric files (skipped categories are not even decompressed) into `staging`.
3. Every `flush_rows` rows and at the end, flush staging:
   new series → series; delete each file's time range for its series; insert valid rows.
   Negative values (no-data sentinels) and unparsable rows are counted and dropped.
4. At the end, rebuild the hourly rollups of the touched ranges (app/ingest/rollup.py).
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import duckdb

from app.db.connection import Database
from app.ingest.archive import ExportArchive, Limits
from app.ingest.metadata import (
    METADATA_NAME,
    ExportMetadata,
    MetadataError,
    infer_interval_sec,
    parse_metadata,
)
from app.ingest.parsers.export_tool_csv import STAGING_DDL, ParseError, load_csv
from app.ingest.registry import KNOWN_CATEGORIES, classify
from app.ingest.rollup import TOUCHED_DDL, rebuild_touched
from app.ingest.units import upsert_catalog

log = logging.getLogger(__name__)

DEFAULT_FLUSH_ROWS = 3_000_000


class NeedsArray(Exception):
    """No usable export_metadata and no array chosen by the user."""


@dataclass
class IngestOptions:
    limits: Limits
    skip_categories: frozenset[str] = frozenset()
    array_id: int | None = None  # user-chosen array; used when metadata is missing
    flush_rows: int = DEFAULT_FLUSH_ROWS


@dataclass
class IngestResult:
    array_id: int = 0
    serial: str | None = None
    model: str | None = None
    period_from: datetime | None = None
    period_to: datetime | None = None
    interval_sec: int | None = None
    points: int = 0
    files: int = 0
    skipped_negative: int = 0
    skipped_invalid: int = 0
    warnings: list[tuple[str, str]] = field(default_factory=list)


def _read_metadata(archive: Path, work_dir: Path, limits: Limits) -> ExportMetadata | None:
    reader = ExportArchive(archive, work_dir, limits, include=lambda p: p == (METADATA_NAME,))
    for member in reader:
        if member.parts == (METADATA_NAME,):
            return parse_metadata(member.path.read_bytes()[: 1024 * 1024])
    return None


def _resolve_array(
    cur: duckdb.DuckDBPyConnection, meta: ExportMetadata | None, opts: IngestOptions
) -> tuple[int, str | None, str | None]:
    if meta is None:
        if opts.array_id is None:
            raise NeedsArray("export_metadata not found; choose the array manually")
        row = cur.execute("SELECT id, serial, model FROM arrays WHERE id = ?", [opts.array_id])
        found = row.fetchone()
        if not found:
            raise NeedsArray(f"array {opts.array_id} does not exist")
        return found
    row = cur.execute("SELECT id, model FROM arrays WHERE serial = ?", [meta.serial]).fetchone()
    if row:
        if meta.model and meta.model != row[1]:
            cur.execute("UPDATE arrays SET model = ? WHERE id = ?", [meta.model, row[0]])
        return row[0], meta.serial, meta.model or row[1]
    new_id = cur.execute(
        "INSERT INTO arrays (serial, model) VALUES (?, ?) RETURNING id", [meta.serial, meta.model]
    ).fetchone()[0]
    return new_id, meta.serial, meta.model


class _Flusher:
    def __init__(self, cur: duckdb.DuckDBPyConnection, array_id: int, result: IngestResult):
        self.cur = cur
        self.array_id = array_id
        self.result = result
        self.sample_ts: list[datetime] = []

    def flush(self) -> None:
        cur, aid, res = self.cur, self.array_id, self.result
        if not cur.execute("SELECT count(*) FROM staging").fetchone()[0]:
            return

        invalid, negative, lo, hi = cur.execute(
            """
            SELECT count(*) FILTER (ts IS NULL OR value IS NULL OR coalesce(object_id, '') = ''),
                   count(*) FILTER (value < 0),
                   min(ts) FILTER (value >= 0), max(ts) FILTER (value >= 0)
            FROM staging
            """
        ).fetchone()
        res.skipped_invalid += invalid
        res.skipped_negative += negative
        if lo is not None:
            res.period_from = min(filter(None, [res.period_from, lo]))
            res.period_to = max(filter(None, [res.period_to, hi]))
        if not self.sample_ts:
            self.sample_ts = [
                r[0]
                for r in cur.execute(
                    "SELECT DISTINCT ts FROM staging WHERE ts IS NOT NULL ORDER BY ts LIMIT 2000"
                ).fetchall()
            ]

        cur.execute(
            """
            CREATE OR REPLACE TEMP TABLE file_ranges AS
            SELECT category, subcategory, metric, min(ts) AS lo, max(ts) AS hi
            FROM staging WHERE ts IS NOT NULL GROUP BY ALL
            """
        )
        cur.execute(
            """
            INSERT INTO series (array_id, category, subcategory, metric, object_id)
            SELECT DISTINCT ?, st.category, st.subcategory, st.metric, st.object_id
            FROM staging st
            WHERE st.ts IS NOT NULL AND st.value >= 0 AND coalesce(st.object_id, '') <> ''
              AND NOT EXISTS (
                SELECT 1 FROM series s
                WHERE s.array_id = ? AND s.category = st.category
                  AND s.subcategory = st.subcategory AND s.metric = st.metric
                  AND s.object_id = st.object_id)
            """,
            [aid, aid],
        )
        cur.execute(
            """
            DELETE FROM metrics m
            USING series s, file_ranges r
            WHERE m.series_id = s.id AND s.array_id = ?
              AND s.category = r.category AND s.subcategory = r.subcategory
              AND s.metric = r.metric AND m.ts BETWEEN r.lo AND r.hi
            """,
            [aid],
        )
        cur.execute("INSERT INTO touched SELECT * FROM file_ranges")
        inserted = cur.execute(
            """
            INSERT INTO metrics (series_id, ts, value)
            SELECT s.id, st.ts, st.value
            FROM staging st
            JOIN series s ON s.array_id = ? AND s.category = st.category
                 AND s.subcategory = st.subcategory AND s.metric = st.metric
                 AND s.object_id = st.object_id
            WHERE st.ts IS NOT NULL AND st.value >= 0
            """,
            [aid],
        ).fetchone()[0]
        res.points += inserted
        for category, metric in cur.execute(
            "SELECT DISTINCT category, metric FROM file_ranges"
        ).fetchall():
            upsert_catalog(cur, category, metric)
        cur.execute("DELETE FROM staging")


def ingest_archive(
    db: Database, archive: Path, work_dir: Path, opts: IngestOptions
) -> IngestResult:
    """Load an archive. Raises ArchiveError (unsafe/unreadable), NeedsArray, or DB errors;
    on any exception nothing from this archive is committed."""
    result = IngestResult()
    try:
        meta = _read_metadata(archive, work_dir, opts.limits)
    except MetadataError as exc:
        meta = None
        result.warnings.append(("export_metadata", f"unusable metadata: {exc}"))

    skipped_seen: set[str] = set()
    unknown_seen: set[str] = set()

    def include(parts: tuple[str, ...]) -> bool:
        if parts[0] in opts.skip_categories:
            skipped_seen.add(parts[0])
            return False
        return parts != (METADATA_NAME,)

    with db.transaction() as cur:
        result.array_id, result.serial, result.model = _resolve_array(cur, meta, opts)
        cur.execute(STAGING_DDL)
        cur.execute(TOUCHED_DDL)
        flusher = _Flusher(cur, result.array_id, result)
        staged = 0
        for member in ExportArchive(archive, work_dir, opts.limits, include=include):
            mf = classify(member.parts)
            if mf is None:
                result.warnings.append((member.source, "unexpected path, skipped"))
                continue
            if "." in mf.metric:  # an extension other than .zip/.gz/.csv is left: not a metric file
                ext = mf.metric.rsplit(".", 1)[-1]
                result.warnings.append((member.source, f"not a metric file (.{ext}), skipped"))
                continue
            if mf.category not in KNOWN_CATEGORIES and mf.category not in unknown_seen:
                unknown_seen.add(mf.category)
                result.warnings.append(
                    ("", f"unknown category '{mf.category}': loaded with the generic rule")
                )
            try:
                parsed = load_csv(cur, member.path, mf)
            except ParseError as exc:
                result.warnings.append((member.source, f"unreadable file skipped: {exc}"))
                continue
            result.files += 1
            result.warnings.extend((member.source, w) for w in parsed.warnings)
            staged += parsed.rows
            if staged >= opts.flush_rows:
                flusher.flush()
                staged = 0
        flusher.flush()
        rebuild_touched(cur, result.array_id)
        cur.execute("DROP TABLE IF EXISTS staging")
        cur.execute("DROP TABLE IF EXISTS touched")
        cur.execute("DROP TABLE IF EXISTS file_ranges")

    if skipped_seen:
        names = ", ".join(sorted(skipped_seen))
        result.warnings.append(("", f"categories skipped by configuration: {names}"))
    result.interval_sec = (meta.sampling_sec if meta else None) or infer_interval_sec(
        flusher.sample_ts
    )
    if result.skipped_invalid:
        result.warnings.append(("", f"{result.skipped_invalid} rows with invalid values skipped"))
    log.info(
        "Ingested %s: array=%s points=%d negative=%d invalid=%d files=%d",
        archive.name,
        result.serial,
        result.points,
        result.skipped_negative,
        result.skipped_invalid,
        result.files,
    )
    return result
