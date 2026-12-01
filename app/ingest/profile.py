"""Read-only profile of an export archive, per metric file (CLI `profile`).

Used to verify categories on real data and to study new samples before
writing code: object counts, ID examples, value ranges, sentinel shares, whether a counter
only ever grows (cumulative), and the unit the rules infer. Nothing is written to the DB.
"""

import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

import duckdb

from app.ingest.archive import ExportArchive, Limits
from app.ingest.metadata import METADATA_NAME
from app.ingest.parsers.export_tool_csv import STAGING_DDL, ParseError, load_csv
from app.ingest.registry import classify
from app.ingest.units import unit_info


@dataclass
class MetricProfile:
    category: str
    subcategory: str
    metric: str
    rows: int
    objects: int
    example_id: str | None
    ts_from: str | None
    ts_to: str | None
    no_data_1: int  # value -1
    no_data_3: int  # value -3
    other_negative: int
    invalid: int  # empty / non-numeric
    min: float | None
    p50: float | None
    p99: float | None
    max: float | None
    all_zero_objects: int  # objects whose valid values are all 0
    steps: int  # consecutive valid pairs per object
    decreases: int  # pairs where the value went down (0 with steps > 0 → cumulative counter?)
    source_unit: str | None
    display_unit: str | None
    error: str | None = None

    @property
    def header_only(self) -> bool:
        return self.rows == 0 and self.error is None

    def as_dict(self) -> dict:
        return asdict(self)


STATS_SQL = """
WITH v AS (SELECT object_id, ts, value FROM staging),
ok AS (SELECT * FROM v WHERE value >= 0),
seq AS (
    SELECT value, lag(value) OVER (PARTITION BY object_id ORDER BY ts) AS prev FROM ok
),
per_obj AS (SELECT object_id, max(value) AS mx FROM ok GROUP BY object_id)
SELECT
    (SELECT count(*) FROM v),
    (SELECT count(DISTINCT object_id) FROM v),
    (SELECT min(object_id) FROM ok),
    (SELECT strftime(min(ts), '%Y-%m-%d %H:%M') FROM v),
    (SELECT strftime(max(ts), '%Y-%m-%d %H:%M') FROM v),
    (SELECT count(*) FROM v WHERE value = -1),
    (SELECT count(*) FROM v WHERE value = -3),
    (SELECT count(*) FROM v WHERE value < 0 AND value NOT IN (-1, -3)),
    (SELECT count(*) FROM v WHERE value IS NULL),
    (SELECT min(value) FROM ok),
    (SELECT quantile_cont(value, 0.5) FROM ok),
    (SELECT quantile_cont(value, 0.99) FROM ok),
    (SELECT max(value) FROM ok),
    (SELECT count(*) FROM per_obj WHERE mx = 0),
    (SELECT count(*) FROM seq WHERE prev IS NOT NULL),
    (SELECT count(*) FROM seq WHERE prev IS NOT NULL AND value < prev)
"""


def _unreadable(category: str, subcategory: str, metric: str, error: str) -> MetricProfile:
    info = unit_info(category, metric)
    return MetricProfile(
        category=category, subcategory=subcategory, metric=metric, rows=0, objects=0,
        example_id=None, ts_from=None, ts_to=None, no_data_1=0, no_data_3=0, other_negative=0,
        invalid=0, min=None, p50=None, p99=None, max=None, all_zero_objects=0, steps=0,
        decreases=0, source_unit=info.source, display_unit=info.unit, error=error,
    )  # fmt: skip


def profile_archive(
    archive: Path,
    limits: Limits,
    category: str | None = None,
    subcategory: str | None = None,
    skip_categories: frozenset[str] = frozenset(),
) -> list[MetricProfile]:
    """Profile every metric file (optionally one category / subcategory). Categories in
    `skip_categories` are left out unless asked for explicitly with `category`."""

    def include(parts: tuple[str, ...]) -> bool:
        if parts == (METADATA_NAME,):
            return False
        if category is not None:
            if parts[0] != category:
                return False
            return subcategory is None or (len(parts) == 3 and parts[1] == subcategory)
        return parts[0] not in skip_categories

    out: list[MetricProfile] = []
    conn = duckdb.connect(":memory:")
    try:
        with tempfile.TemporaryDirectory(prefix="pm-profile-") as tmp:
            for member in ExportArchive(archive, Path(tmp), limits, include=include):
                mf = classify(member.parts)
                if mf is None:
                    continue
                conn.execute(STAGING_DDL)
                conn.execute("DELETE FROM staging")
                info = unit_info(mf.category, mf.metric)
                try:
                    load_csv(conn, member.path, mf)
                except ParseError as exc:
                    out.append(_unreadable(mf.category, mf.subcategory, mf.metric, str(exc)))
                    continue
                row = conn.execute(STATS_SQL).fetchone()
                out.append(
                    MetricProfile(
                        mf.category, mf.subcategory, mf.metric, *row, info.source, info.unit
                    )  # fmt: skip
                )
    finally:
        conn.close()
    out.sort(key=lambda p: (p.category, p.subcategory, p.metric))
    return out


def _num(v: float | None) -> str:
    if v is None:
        return "-"
    return f"{v:,.0f}" if abs(v) >= 100 or float(v).is_integer() else f"{v:.2f}"


def format_table(profiles: list[MetricProfile]) -> str:
    """Plain-text report, one line per metric file."""
    head = (
        f"{'category/sub/metric':<58} {'rows':>10} {'obj':>5} {'-1/-3 %':>8} "
        f"{'min':>8} {'p50':>9} {'p99':>10} {'max':>11} {'0-obj':>5} {'mono':>4}  unit"
    )
    lines = [head, "-" * len(head)]
    for p in profiles:
        name = "/".join(x for x in (p.category, p.subcategory, p.metric) if x)
        if p.error:
            lines.append(f"{name:<58} ERROR: {p.error}")
            continue
        if p.header_only:
            lines.append(f"{name:<58} {0:>10} {'':>5} header only")
            continue
        sentinel = 100 * (p.no_data_1 + p.no_data_3) / p.rows if p.rows else 0
        rising = p.steps and p.decreases == 0 and (p.max or 0) > (p.min or 0)
        mono = "yes" if rising else ""  # never decreases: cumulative counter?
        unit = p.source_unit or "-"
        if p.display_unit != p.source_unit:
            unit += f" -> {p.display_unit}"
        lines.append(
            f"{name:<58} {p.rows:>10,} {p.objects:>5} {sentinel:>7.1f}% "
            f"{_num(p.min):>8} {_num(p.p50):>9} {_num(p.p99):>10} {_num(p.max):>11} "
            f"{p.all_zero_objects:>5} {mono:>4}  {unit}"
        )
    files = len(profiles)
    empty = sum(p.header_only for p in profiles)
    bad = sum(bool(p.error) for p in profiles)
    lines.append(f"{files} metric files, {empty} header-only, {bad} unreadable")
    return "\n".join(lines)
