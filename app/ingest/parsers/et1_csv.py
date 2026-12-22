"""Parser for Export Tool 1 CSVs.

A file is a 5-line preamble + blank line, then blocks of a wide table: each block starts with a
header `"No.","time","<obj 1>",…` and repeats the whole time axis for its objects. The file is
parsed by DuckDB in one statement (no per-row Python): `read_text` + line numbers, a running sum
over header lines numbers the blocks, and header and data cells are joined on (block, column).
Rows land in `staging` like ET2 rows; the loader drops negatives (no-data codes) and never
creates objects that have no value ≥ 0.
"""

import codecs
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import duckdb

from app.ingest.parsers.export_tool_csv import STAGING_DDL, ParseError

PREAMBLE_LINES = 6  # 5 lines + a blank one
CHUNK = 8 * 1024 * 1024
SERIAL = re.compile(r"^\"?Serial number\s*:\s*(\d+)\s*(?:\((.*)\))?\"?\s*$")
STAMP = re.compile(r"^(From|To)\s*:\s*(\d{4}/\d{2}/\d{2} \d{2}:\d{2})\s*$")
SAMPLING = re.compile(r"^sampling rate\s*:\s*(\d+)\s*$")

# Object suffix in the file name: one file per parent object (§6). The base file without the
# suffix belongs to the same metric (objects `ALL` + `<suffix>/<column>`).
SUFFIXES = (re.compile(r"^(?P<metric>.+)_(?P<suffix>MPU-\d{3})$"),
            re.compile(r"^(?P<metric>.+)_(?P<suffix>\d+-\d+)$"))  # fmt: skip

# Files whose columns are system-wide metrics, unit in brackets (§6c).
SYSTEM_FILES = frozenset({"RemoteCopy", "UniversalReplicator"})
SYSTEM_OBJECT = "ALL"

# Categories seen in real exports (§7). Others load by the generic rule with a warning.
KNOWN_CATEGORIES = frozenset({
    "LDEVEachOfCU", "LU", "PG", "PhyExLDEV", "PhyLDEV", "PhyMPU", "PhyPG", "PhyProc",
    "PhyProcDetail", "Port", "RCLDEV", "RCLU", "RemoteCopy", "UniversalReplicator", "URJNL",
    "URLDEV", "URLU",
})  # fmt: skip

# A single CSV uploaded without its `_dat` container: category from the file name (§2).
PREFIX_CATEGORIES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p), c)
    for p, c in (
        (r"^LDEV_", "LDEVEachOfCU"),
        (r"^RCLDEV_", "RCLDEV"),
        (r"^URLDEV_", "URLDEV"),
        (r"^LU_", "LU"),
        (r"^RCLU_", "RCLU"),
        (r"^URLU_", "URLU"),
        (r"^URJNL_", "URJNL"),
        (r"^PG_", "PG"),
        (r"^Port_", "Port"),
        (r"^PHY_MPU_MPU-", "PhyProcDetail"),
        (r"^PHY_(Long|Short)_MP$", "PhyProc"),
        (r"^PHY_(Long|Short)_PG$", "PhyPG"),
        (r"^PHY_(Long|Short)_LDEV", "PhyLDEV"),
        (r"^PHY_", "PhyMPU"),
        (r"^RemoteCopy$", "RemoteCopy"),
        (r"^UniversalReplicator$", "UniversalReplicator"),
    )
)
PER_CU = frozenset({"LDEVEachOfCU", "RCLDEV", "URLDEV"})
# Never imported, whatever the settings: cells are text (top-100 consumers per MP), not values.
UNSUPPORTED = frozenset({"PhyProcDetail"})
CU_TAIL = re.compile(r"^(?P<metric>.+?)(?P<cu>[0-9A-F]{2})$")
UNKNOWN = "Unknown"


@dataclass(frozen=True)
class Preamble:
    name: str
    serial: str
    model: str | None
    start: datetime | None
    end: datetime | None
    sampling_min: int


@dataclass(frozen=True)
class FileMap:
    """How a file maps to the common model (§6)."""

    category: str
    metric: str  # for system files: unused, each column is a metric
    prefix: str | None = None  # object prefix from a file-name suffix
    system: bool = False


@dataclass
class Et1ParseResult:
    rows: int = 0
    category: str = ""
    fmap: FileMap | None = None
    preamble: Preamble | None = None
    warnings: list[str] = field(default_factory=list)


def read_preamble(path: Path) -> Preamble:
    with path.open("r", encoding="ascii", errors="replace", newline="") as fh:
        lines = [fh.readline().rstrip("\r\n") for _ in range(PREAMBLE_LINES - 1)]
    m = SERIAL.match(lines[1].strip()) if len(lines) > 1 else None
    if not m:
        raise ParseError("not an Export Tool 1 CSV (no 'Serial number' line)")
    stamps: dict[str, datetime] = {}
    for line in lines[2:4]:
        s = STAMP.match(line.strip())
        if s:
            stamps[s.group(1)] = datetime.strptime(s.group(2), "%Y/%m/%d %H:%M")
    rate = SAMPLING.match(lines[4].strip())
    if not rate or int(rate.group(1)) <= 0:
        raise ParseError(f"no usable 'sampling rate' line: {lines[4]!r}")
    model = (m.group(2) or "").strip() or None
    return Preamble(
        lines[0].strip(), m.group(1), model, stamps.get("From"), stamps.get("To"),
        int(rate.group(1)),
    )  # fmt: skip


def map_file(category: str | None, group: str | None, stem: str) -> tuple[FileMap, list[str]]:
    """Category, metric and object prefix of one CSV; warnings for guesses."""
    warnings: list[str] = []
    if category is None:
        category = next((c for p, c in PREFIX_CATEGORIES if p.search(stem)), None)
        if category is None:
            category = UNKNOWN
            warnings.append(f"no *_dat container and unknown file name; category '{UNKNOWN}'")
        if category in PER_CU and group is None:
            m = CU_TAIL.match(stem)
            if m:
                group = m.group("metric")
    if group is not None:
        # Per-CU file: the metric is the per-metric zip/folder; the CU is in the object ID.
        return FileMap(category, group), warnings
    if category in SYSTEM_FILES and stem == category:
        return FileMap(category, stem, system=True), warnings
    for pattern in SUFFIXES:
        m = pattern.match(stem)
        if m:
            return FileMap(category, m.group("metric"), prefix=m.group("suffix")), warnings
    return FileMap(category, stem), warnings


# Lines of the batch's files: per file, numbered lines after the preamble, each with its block
# number (0 = before the first header). One pipeline over read_text, so DuckDB runs it on all
# threads (a materialized table of a few row groups would run the cell explosion on one or two).
LINES_CTE = f"""
lines AS (
    SELECT filename AS file, generate_subscripts(l, 1) AS rn, unnest(l) AS line
    FROM (SELECT filename, string_split(replace(content, chr(13), ''), chr(10)) AS l
          FROM read_text(?))
), marked AS (
    SELECT file, rn, line, starts_with(line, '"No.","time"') AS hdr,
           sum(starts_with(line, '"No.","time"')::INTEGER)
               OVER (PARTITION BY file ORDER BY rn) AS blk
    FROM lines WHERE rn > {PREAMBLE_LINES} AND trim(line) <> ''
)
"""

# Per file: orphan lines before the first header, rows shorter than their header, block count.
CHECK_SQL = f"""
WITH {LINES_CTE}, widths AS (
    SELECT file, blk, len(string_split(line, ',')) AS width FROM marked WHERE hdr
)
SELECT m.file,
       count(*) FILTER (m.blk = 0),
       count(*) FILTER (m.blk > 0 AND NOT m.hdr AND len(string_split(m.line, ',')) < w.width),
       count(*) FILTER (m.hdr)
FROM marked m LEFT JOIN widths w USING (file, blk)
GROUP BY m.file
"""

# One staging row per (data row, object column) for files that share one mapping. Category,
# metric and sampling are plain parameters, and the metric/object expressions are chosen in
# Python ({metric}, {object}): the statement then runs ~3× faster on 8M cells than with the
# mapping taken per row from a table or a CASE. Values that are not numbers become NULL;
# negatives are kept here and dropped by the loader. {select} reads the `parsed` rows.
PARSE_SQL = f"""
INSERT INTO staging
WITH {LINES_CTE}, heads AS (
    SELECT file, blk, generate_subscripts(f, 1) AS pos, trim(unnest(f), '"') AS name
    FROM (SELECT file, blk, string_split(line, ',') AS f FROM marked WHERE hdr)
), cells AS (
    SELECT file, blk, trim(f[2], '"') AS ts, generate_subscripts(f, 1) AS pos, unnest(f) AS v
    FROM (SELECT file, blk, string_split(line, ',') AS f FROM marked WHERE NOT hdr AND blk > 0)
), parsed AS (
    SELECT ? AS category, {{metric}} AS metric, {{object}} AS object_id,
           try_strptime(c.ts, '%Y/%m/%d %H:%M') AS ts,
           TRY_CAST(nullif(trim(c.v, '" '), '') AS DOUBLE) AS value, ? AS interval_sec
    FROM cells c JOIN heads h USING (file, blk, pos)
    WHERE c.pos > 2
)
{{select}}
"""
PLAIN_SELECT = "SELECT category, '', metric, object_id, ts, value, interval_sec FROM parsed"

# PhyProc (§6b): columns are MPs (`MPU-010.MP010-00`). The cores go to subcategory `MP` as they
# are; subcategory `MPU` gets one object per MPU (`MPU-010`) = the mean busy of its cores that
# have a value (no-data codes excluded), the level ET2 reports as `MPU/Utilization_Rate`.
MPU_SUBCATEGORY, MP_SUBCATEGORY = "MPU", "MP"
MPU_AGGREGATE_CATEGORIES = frozenset({"PhyProc"})
MPU_AGGREGATE_SELECT = f"""
SELECT category, '{MP_SUBCATEGORY}', metric, object_id, ts, value, interval_sec FROM parsed
UNION ALL
SELECT any_value(category), '{MPU_SUBCATEGORY}', metric, split_part(object_id, '.', 1), ts,
       avg(value), any_value(interval_sec)
FROM parsed WHERE ts IS NOT NULL AND value >= 0
GROUP BY metric, split_part(object_id, '.', 1), ts
"""
# System files (§6c): column = metric without its bracketed unit, one object for the system.
SYSTEM_METRIC_SQL = r"trim(regexp_replace(h.name, '\s*\([^)]*\)\s*$', ''))"


def _parse_statement(category: str, metric: str, prefix: str | None, system: bool, interval: int):
    """(SQL, parameters after the file list) for files sharing one mapping."""
    select = PLAIN_SELECT
    if system:
        sql = PARSE_SQL.format(metric=SYSTEM_METRIC_SQL, object=f"'{SYSTEM_OBJECT}'", select=select)
        return sql, [category, interval]
    if prefix:
        sql = PARSE_SQL.format(metric="?", object="? || h.name", select=select)
        return sql, [category, metric, f"{prefix}/", interval]
    if category in MPU_AGGREGATE_CATEGORIES:
        select = MPU_AGGREGATE_SELECT
    sql = PARSE_SQL.format(metric="?", object="h.name", select=select)
    return sql, [category, metric, interval]


@dataclass(frozen=True)
class BatchFile:
    path: Path
    category: str | None
    group: str | None
    stem: str


def _check_text(path: Path) -> None:
    """DuckDB's read_text fails on invalid UTF-8, and inside the ingest transaction any failed
    statement aborts the whole upload (DuckDB has no savepoints): reject such a file up front."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        with path.open("rb") as fh:
            while chunk := fh.read(CHUNK):
                decoder.decode(chunk)
            decoder.decode(b"", final=True)
    except UnicodeDecodeError as exc:
        raise ParseError(f"not valid text (byte {exc.start} of a chunk)") from exc


def _prepare(f: BatchFile) -> Et1ParseResult:
    """Preamble, mapping and text check of one file. Raises ParseError."""
    result = Et1ParseResult()
    pre = read_preamble(f.path)
    _check_text(f.path)
    result.preamble = pre
    fmap, result.warnings = map_file(f.category, f.group, f.stem)
    result.category = fmap.category
    result.fmap = fmap
    if pre.name and pre.name.lower() != f"{f.stem}.csv".lower():
        result.warnings.append(f"preamble names the file {pre.name!r}")
    return result


def _run(cur: duckdb.DuckDBPyConnection, files: list[BatchFile], results: list) -> None:
    """Check and parse the files (already prepared) in two statements. Raises duckdb.Error."""
    paths = [str(f.path) for f in files]
    checks = {row[0]: row[1:] for row in cur.execute(CHECK_SQL, [paths]).fetchall()}
    rows = []
    for f, res in zip(files, results, strict=True):
        orphans, short, headers = checks.get(str(f.path), (0, 0, 0))
        if orphans:
            res.warnings.append(f"{orphans} lines before the first block header ignored")
        if short:
            res.warnings.append(f"{short} rows shorter than their block header; missing values")
        if not headers:
            res.warnings.append('no data block (header line \'"No.","time"\' missing)')
            continue
        m = res.fmap
        rows.append(
            (str(f.path), m.category, m.metric, m.prefix, m.system, res.preamble.sampling_min * 60)
        )
    groups: dict[tuple, list[str]] = {}
    for path, *mapping in rows:
        groups.setdefault(tuple(mapping), []).append(path)
    for mapping, paths in groups.items():
        sql, params = _parse_statement(*mapping)
        cur.execute(sql, [paths, *params])


def load_batch(
    cur: duckdb.DuckDBPyConnection, files: list[BatchFile]
) -> list[Et1ParseResult | ParseError]:
    """Append several ET1 CSVs to `staging` in one statement (many small per-CU files cost one
    query instead of one each). Per file: its Et1ParseResult, or the ParseError that skipped it
    (bad preamble, not valid text). A DuckDB error after these checks fails the batch: it has
    aborted the transaction anyway, so nothing could be retried."""
    cur.execute(STAGING_DDL)
    out: list[Et1ParseResult | ParseError] = []
    good: list[tuple[BatchFile, Et1ParseResult]] = []
    for f in files:
        try:
            res = _prepare(f)
        except ParseError as exc:
            out.append(exc)
            continue
        out.append(res)
        good.append((f, res))
    if not good:
        return out
    before = cur.execute("SELECT count(*) FROM staging").fetchone()[0]
    _run(cur, [f for f, _ in good], [r for _, r in good])
    good[0][1].rows = cur.execute("SELECT count(*) FROM staging").fetchone()[0] - before
    return out  # rows: the batch total on its first file (the loader sums them)


def load_csv(
    cur: duckdb.DuckDBPyConnection, path: Path, category: str | None, group: str | None, stem: str
) -> Et1ParseResult:
    """Append one ET1 CSV to the `staging` temp table. Raises ParseError if unreadable."""
    result = load_batch(cur, [BatchFile(path, category, group, stem)])[0]
    if isinstance(result, ParseError):
        raise result
    return result
