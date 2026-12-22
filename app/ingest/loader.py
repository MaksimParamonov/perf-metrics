"""Load one export archive into the DB (one transaction per flush).

Flow (see docs/components.md):
1. Read export_metadata first → array (serial, model), sampling.
2. Stream metric files (skipped categories are not even decompressed) into `staging`.
3. Every `flush_rows` rows and at the end, flush staging and commit:
   new series → series; delete earlier uploads' rows in each file's time range and any row
   with the same (series_id, ts); insert valid rows, deduplicated, in time order.
   Negative values (no-data sentinels) and unparsable rows are counted and dropped.
   Every series belongs to one source (`et2` here) and keeps its own sampling interval.
4. At the end, rebuild the hourly rollups of the touched ranges (app/ingest/rollup.py).

Committing per flush keeps memory bounded. An upload that fails after a commit keeps what it
wrote, gets its rollups rebuilt and raises PartialIngest; loading the file again completes it.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import duckdb

from app.db.connection import Database
from app.ingest.archive import ExportArchive, Limits
from app.ingest.detect import AUTO, ET1, LABELS, FormatError, detect
from app.ingest.et1_archive import Et1Archive, Et1File
from app.ingest.metadata import (
    METADATA_NAME,
    ExportMetadata,
    MetadataError,
    infer_interval_sec,
    parse_metadata,
)
from app.ingest.parsers.et1_csv import KNOWN_CATEGORIES as ET1_CATEGORIES
from app.ingest.parsers.et1_csv import UNSUPPORTED, BatchFile, Preamble, read_preamble
from app.ingest.parsers.et1_csv import load_batch as load_et1_batch
from app.ingest.parsers.export_tool_csv import STAGING_DDL, ParseError, load_csv
from app.ingest.registry import KNOWN_CATEGORIES, classify
from app.ingest.rollup import TOUCHED_DDL, rebuild_touched
from app.ingest.units import upsert_catalog

log = logging.getLogger(__name__)

DEFAULT_FLUSH_ROWS = 3_000_000
# ET1 files parsed in one statement: up to this many bytes / files of one container.
BATCH_BYTES = 64 * 1024 * 1024  # an LU CSV is ~48 MB: one per statement
BATCH_FILES = 500


class NeedsArray(Exception):
    """No usable export_metadata and no array chosen by the user."""


class PartialIngest(Exception):
    """The ingest failed after some flushes were committed; their rows stay (with rollups)."""

    def __init__(self, result: "IngestResult", cause: BaseException) -> None:
        self.result = result
        self.cause = cause
        super().__init__(
            f"interrupted after {result.committed_points:,} points were loaded "
            f"({type(cause).__name__}: {cause}); upload the file again to complete it"
        )


@dataclass
class IngestOptions:
    limits: Limits
    skip_categories: frozenset[str] = frozenset()
    array_id: int | None = None  # user-chosen array; used when metadata is missing
    flush_rows: int = DEFAULT_FLUSH_ROWS
    format: str = AUTO  # auto | et1 | et2
    et1_skip_categories: frozenset[str] = frozenset()
    # Imported for this upload although a skip list names them (e.g. "Include LU").
    include_categories: frozenset[str] = frozenset()


@dataclass
class IngestResult:
    array_id: int = 0
    source: str = "et2"
    serial: str | None = None
    model: str | None = None
    period_from: datetime | None = None
    period_to: datetime | None = None
    interval_sec: int | None = None
    points: int = 0
    committed_points: int = 0  # points in committed flushes (all of them once ingest returns)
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
        self.source = result.source
        self.result = result
        self.sample_ts: list[datetime] = []
        # Series this upload has written so far: a later flush of the same metric (ET1 spreads
        # one metric over many files) must not range-replace them.
        cur.execute("CREATE OR REPLACE TEMP TABLE upload_series (id INTEGER)")

    def flush(self) -> None:
        cur, aid, src, res = self.cur, self.array_id, self.source, self.result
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
            SELECT ?::VARCHAR AS source, category, subcategory, metric, min(ts) AS lo, max(ts) AS hi
            FROM staging WHERE ts IS NOT NULL GROUP BY ALL
            """,
            [src],
        )
        # One row per series key: the text keys are matched to series once per flush, and the
        # points join on the small key map instead of the series table.
        cur.execute(
            """
            CREATE OR REPLACE TEMP TABLE flush_keys AS
            SELECT category, subcategory, metric, object_id, min(interval_sec) AS iv
            FROM staging
            WHERE ts IS NOT NULL AND value >= 0 AND coalesce(object_id, '') <> ''
            GROUP BY ALL
            """
        )
        cur.execute(
            """
            INSERT INTO series (array_id, source, category, subcategory, metric, object_id,
                                interval_sec)
            SELECT ?, ?, k.category, k.subcategory, k.metric, k.object_id, k.iv
            FROM flush_keys k
            WHERE NOT EXISTS (
                SELECT 1 FROM series s
                WHERE s.array_id = ? AND s.source = ? AND s.category = k.category
                  AND s.subcategory = k.subcategory AND s.metric = k.metric
                  AND s.object_id = k.object_id)
            """,
            [aid, src, aid, src],
        )
        cur.execute(
            """
            CREATE OR REPLACE TEMP TABLE key_map AS
            SELECT s.id, s.interval_sec, k.category, k.subcategory, k.metric, k.object_id, k.iv
            FROM flush_keys k
            JOIN series s ON s.array_id = ? AND s.source = ? AND s.category = k.category
                 AND s.subcategory = k.subcategory AND s.metric = k.metric
                 AND s.object_id = k.object_id
            """,
            [aid, src],
        )
        # Sampling stated by the file (ET1): the smallest interval seen for a series wins.
        cur.execute(
            """
            UPDATE series s SET interval_sec = k.iv
            FROM key_map k
            WHERE s.id = k.id AND k.iv IS NOT NULL
              AND (k.interval_sec IS NULL OR k.interval_sec > k.iv)
            """
        )
        # Range replace: earlier uploads' rows of these metrics in the files' time ranges.
        # Every raw row of a finished upload has its hourly rollup, so the small hourly table
        # finds the series that can have such rows; a first load deletes (and scans) nothing.
        cur.execute(
            """
            CREATE OR REPLACE TEMP TABLE replace_series AS
            SELECT DISTINCT s.id, r.lo, r.hi
            FROM series s
            JOIN file_ranges r ON s.source = r.source AND s.category = r.category
                 AND s.subcategory = r.subcategory AND s.metric = r.metric
            JOIN metrics_hourly h ON h.series_id = s.id
                 AND h.hour BETWEEN date_trunc('hour', r.lo) AND r.hi
            WHERE s.array_id = ? AND s.id NOT IN (SELECT id FROM upload_series)
            """,
            [aid],
        )
        if cur.execute("SELECT count(*) FROM replace_series").fetchone()[0]:
            cur.execute(
                """
                DELETE FROM metrics m USING replace_series r
                WHERE m.series_id = r.id AND m.ts BETWEEN r.lo AND r.hi
                """
            )
        cur.execute("DROP TABLE replace_series")
        # The flush's points, one per (series, ts): a CSV present twice in an archive is
        # stored once.
        cur.execute(
            """
            CREATE OR REPLACE TEMP TABLE flush_points AS
            SELECT k.id AS series_id, st.ts, any_value(st.value) AS value
            FROM staging st
            JOIN key_map k USING (category, subcategory, metric, object_id)
            WHERE st.ts IS NOT NULL AND st.value >= 0
            GROUP BY ALL
            """
        )
        # Same key already stored: written by an earlier flush of this upload, or by an
        # interrupted load of the same file (no rollups yet, so the range replace misses it).
        cur.execute(
            """
            DELETE FROM metrics m USING flush_points p
            WHERE m.series_id = p.series_id AND m.ts = p.ts
            """
        )
        # Time order keeps `ts` run-length encoded: 25% smaller than today's order, and half
        # the size of (series_id, ts) order; chart queries are as fast.
        inserted = cur.execute(
            """
            INSERT INTO metrics (series_id, ts, value)
            SELECT series_id, ts, value FROM flush_points ORDER BY ts, series_id
            """
        ).fetchone()[0]
        res.points += inserted
        cur.execute(
            "INSERT INTO upload_series SELECT id FROM key_map "
            "WHERE id NOT IN (SELECT id FROM upload_series)"
        )
        cur.execute("INSERT INTO touched SELECT * FROM file_ranges")
        for category, metric in cur.execute(
            "SELECT DISTINCT category, metric FROM file_ranges"
        ).fetchall():
            upsert_catalog(cur, category, metric, src)
        cur.execute("DELETE FROM staging")
        for table in ("flush_keys", "key_map", "flush_points"):
            cur.execute(f"DROP TABLE {table}")
        cur.execute("COMMIT")
        cur.execute("BEGIN TRANSACTION")
        res.committed_points = res.points


def _set_upload_interval(cur: duckdb.DuckDBPyConnection, res: IngestResult) -> None:
    """ET2 states one sampling per export (metadata, else inferred): give it to the series this
    upload touched that have no smaller interval yet."""
    if not res.interval_sec:
        return
    cur.execute(
        """
        UPDATE series s SET interval_sec = ?
        FROM (SELECT DISTINCT source, category, subcategory, metric FROM touched) t
        WHERE s.array_id = ? AND s.source = t.source AND s.category = t.category
          AND s.subcategory = t.subcategory AND s.metric = t.metric
          AND (s.interval_sec IS NULL OR s.interval_sec > ?)
        """,
        [res.interval_sec, res.array_id, res.interval_sec],
    )


def _finish(cur: duckdb.DuckDBPyConnection, result: IngestResult) -> None:
    """End of an ingest transaction: series intervals, hourly rollups, temp tables.
    ET1 files state their own sampling (already on the series); ET2 has one per upload."""
    if result.source != ET1:
        _set_upload_interval(cur, result)
    rebuild_touched(cur, result.array_id)
    for table in ("staging", "touched", "file_ranges", "upload_series"):
        cur.execute(f"DROP TABLE IF EXISTS {table}")


@contextmanager
def _ingest_transaction(db: Database, result: IngestResult) -> Iterator[duckdb.DuckDBPyConnection]:
    """The ingest's write session; each flush commits and opens the next transaction. On an
    error after a commit, the open (uncommitted) part is rolled back, the committed part gets
    its rollups and PartialIngest is raised; before any commit, nothing is kept."""
    with db.transaction() as cur:
        try:
            yield cur
        except Exception as exc:
            if not result.committed_points:
                raise
            with suppress(duckdb.Error):  # a failed COMMIT already ended the transaction
                cur.execute("ROLLBACK")
            cur.execute("BEGIN TRANSACTION")
            _finish(cur, result)
            cur.execute("COMMIT")
            cur.execute("BEGIN TRANSACTION")  # ended (empty) by db.transaction's rollback
            result.points = result.committed_points
            raise PartialIngest(result, exc) from exc


def _ingest_et2(
    db: Database,
    archive: Path,
    work_dir: Path,
    opts: IngestOptions,
    result: IngestResult,
    skipped_seen: set[str],
) -> None:
    try:
        meta = _read_metadata(archive, work_dir, opts.limits)
    except MetadataError as exc:
        meta = None
        result.warnings.append(("export_metadata", f"unusable metadata: {exc}"))

    unknown_seen: set[str] = set()

    skip = opts.skip_categories - opts.include_categories

    def include(parts: tuple[str, ...]) -> bool:
        if parts[0] in skip:
            skipped_seen.add(parts[0])
            return False
        return parts != (METADATA_NAME,)

    with _ingest_transaction(db, result) as cur:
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
        result.interval_sec = (meta.sampling_sec if meta else None) or infer_interval_sec(
            flusher.sample_ts
        )
        _finish(cur, result)


def _resolve_et1_array(
    cur: duckdb.DuckDBPyConnection, pre: Preamble
) -> tuple[int, str, str | None]:
    """Array by the preamble serial. ET1 gives a model family list, so it only fills an empty
    model and never replaces one (ET2 `Product Name` is more precise)."""
    row = cur.execute("SELECT id, model FROM arrays WHERE serial = ?", [pre.serial]).fetchone()
    if row:
        if row[1] is None and pre.model:
            cur.execute("UPDATE arrays SET model = ? WHERE id = ?", [pre.model, row[0]])
            return row[0], pre.serial, pre.model
        return row[0], pre.serial, row[1]
    new_id = cur.execute(
        "INSERT INTO arrays (serial, model) VALUES (?, ?) RETURNING id", [pre.serial, pre.model]
    ).fetchone()[0]
    return new_id, pre.serial, pre.model


def _ingest_et1(
    db: Database,
    archive: Path,
    work_dir: Path,
    opts: IngestOptions,
    result: IngestResult,
    skipped_seen: set[str],
) -> None:
    """ET1: the array comes from each file's preamble, sampling is
    per file, categories in `et1_skip_categories` are never decompressed."""
    unknown_seen: set[str] = set()
    unsupported_seen: set[str] = set()
    skip = opts.et1_skip_categories - opts.include_categories

    def include(category: str | None) -> bool:
        if category in UNSUPPORTED:
            unsupported_seen.add(category)
            return False
        if category in skip:
            skipped_seen.add(category)
            return False
        return True

    batch_dir = work_dir / "et1"
    reader = Et1Archive(archive, batch_dir, opts.limits, include=include, keep=True)
    intervals: list[int] = []
    batch: list[Et1File] = []
    batch_bytes = 0

    def drop_files(files: list[Et1File]) -> None:
        for f in files:
            if f.path != archive:  # a single-CSV upload is the stored file itself
                f.path.unlink(missing_ok=True)

    with _ingest_transaction(db, result) as cur:
        cur.execute(STAGING_DDL)
        cur.execute(TOUCHED_DDL)
        flusher: _Flusher | None = None
        staged = 0

        def parse_batch() -> None:
            nonlocal staged, batch_bytes
            files, batch[:] = list(batch), []
            batch_bytes = 0
            try:
                parsed = load_et1_batch(
                    cur, [BatchFile(f.path, f.category, f.group, f.stem) for f in files]
                )
            finally:
                drop_files(files)
            for f, res in zip(files, parsed, strict=True):
                if isinstance(res, ParseError):
                    result.warnings.append((f.source, f"unreadable file skipped: {res}"))
                    continue
                if res.category not in ET1_CATEGORIES and res.category not in unknown_seen:
                    unknown_seen.add(res.category)
                    result.warnings.append(
                        ("", f"unknown category '{res.category}': loaded with the generic rule")
                    )
                result.files += 1
                intervals.append(res.preamble.sampling_min * 60)
                result.warnings.extend((f.source, w) for w in res.warnings)
                staged += res.rows
            if staged >= opts.flush_rows:
                flusher.flush()
                staged = 0

        try:
            for f in reader:
                try:
                    pre = read_preamble(f.path)
                except ParseError as exc:
                    result.warnings.append((f.source, f"unreadable file skipped: {exc}"))
                    drop_files([f])
                    continue
                if flusher is None:
                    result.array_id, result.serial, result.model = _resolve_et1_array(cur, pre)
                    flusher = _Flusher(cur, result.array_id, result)
                elif pre.serial != result.serial:
                    result.warnings.append(
                        (f.source, f"serial {pre.serial} differs from {result.serial}; skipped")
                    )
                    drop_files([f])
                    continue
                # One statement per container (a per-metric zip, a category zip): the files
                # of one metric's CUs share it. Capped so memory stays bounded.
                if batch and (
                    (f.category, f.group) != (batch[0].category, batch[0].group)
                    or batch_bytes >= BATCH_BYTES
                    or len(batch) >= BATCH_FILES
                ):
                    parse_batch()
                batch.append(f)
                batch_bytes += f.path.stat().st_size
            if batch:
                parse_batch()
        finally:
            drop_files(batch)
        result.warnings.extend((name, "not a CSV, skipped") for name in reader.ignored)
        result.warnings.extend(
            ("", f"category '{c}' is not importable (text cells, not values); skipped")
            for c in sorted(unsupported_seen)
        )
        if flusher is None:
            raise FormatError(f"{LABELS[ET1]} upload contains no readable CSV")
        flusher.flush()
        result.interval_sec = min(intervals)
        _finish(cur, result)


def ingest_archive(
    db: Database, archive: Path, work_dir: Path, opts: IngestOptions
) -> IngestResult:
    """Load an archive. Raises ArchiveError (unsafe/unreadable), FormatError (unknown, mixed or
    not the requested format), NeedsArray, or DB errors when nothing was committed, and
    PartialIngest when the failure came after some flushes were committed."""
    result = IngestResult()
    result.source = detect(archive, work_dir, opts.limits, opts.format)
    skipped_seen: set[str] = set()
    load = _ingest_et1 if result.source == ET1 else _ingest_et2
    load(db, archive, work_dir, opts, result, skipped_seen)

    if skipped_seen:
        names = ", ".join(sorted(skipped_seen))
        result.warnings.append(("", f"categories skipped by configuration: {names}"))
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
