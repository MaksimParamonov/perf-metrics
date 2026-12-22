"""Read queries for the array view: tree levels, object lists, time series with downsampling."""

import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.db.connection import Database
from app.services import derived

# Bucket sizes the downsampler snaps to, so zooming yields stable, readable steps.
NICE_BUCKETS = [
    60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800,
]  # fmt: skip
MAX_OBJECTS_PER_SERIES_REQUEST = 200
ET2 = "et2"  # default export format of every query

# (category, subcategory) where objects that are 0 in every metric over the whole history are not
# listed: the export lists every CLPR slot, but only configured CLPRs carry values.
HIDE_IDLE = frozenset({("Cache", "CLPR")})


class QueryError(ValueError):
    pass


def idle_objects(
    db: Database, array_id: int, category: str, subcategory: str, source: str = ET2
) -> list[str]:
    """Objects of a HIDE_IDLE subcategory (ET2) with no value above 0 in any metric, ever.
    Read from the hourly tier: it holds the whole history and is much smaller than raw."""
    if source != ET2 or (category, subcategory) not in HIDE_IDLE:
        return []
    with db.read() as cur:
        rows = cur.execute(
            """
            SELECT s.object_id FROM series s LEFT JOIN metrics_hourly h ON h.series_id = s.id
            WHERE s.array_id = ? AND s.source = 'et2' AND s.category = ? AND s.subcategory = ?
            GROUP BY s.object_id HAVING coalesce(max(h.v_max), 0) <= 0
            ORDER BY s.object_id
            """,
            [array_id, category, subcategory],
        ).fetchall()
    return [r[0] for r in rows]


def _not_idle(
    db: Database, array_id: int, category: str | None = None, subcategory: str | None = None,
    alias: str = "", source: str = ET2,
) -> tuple[str, list]:  # fmt: skip
    """`AND ...` condition on `series` columns that drops idle objects (see HIDE_IDLE)."""
    p = f"{alias}." if alias else ""
    sql, params = "", []
    if source != ET2:
        return sql, params
    for cat, sub in sorted(HIDE_IDLE):
        if category not in (None, cat) or subcategory not in (None, sub):
            continue
        idle = idle_objects(db, array_id, cat, sub)
        if idle:
            sql += (
                f" AND NOT ({p}category = ? AND {p}subcategory = ?"
                f" AND {p}object_id IN ({','.join('?' * len(idle))}))"
            )
            params += [cat, sub, *idle]
    return sql, params


@dataclass(frozen=True)
class SeriesKey:
    category: str
    subcategory: str
    metric: str
    source: str = ET2


def array_interval_sec(db: Database, array_id: int) -> int:
    with db.read() as cur:
        row = cur.execute(
            "SELECT min(interval_sec) FROM uploads "
            "WHERE array_id = ? AND status IN ('done', 'partial')",
            [array_id],
        ).fetchone()
    return int(row[0] or 60)


def sources(db: Database, array_id: int) -> list[str]:
    """Export formats that have data for the array: et2 first, then et1."""
    with db.read() as cur:
        rows = cur.execute(
            "SELECT DISTINCT source FROM series WHERE array_id = ?", [array_id]
        ).fetchall()
    return sorted((r[0] for r in rows), key=lambda s: (s != ET2, s))


def series_interval_sec(db: Database, array_id: int, key: SeriesKey) -> int:
    """Sampling of a metric's series (ET1 files differ: 1 or 15 min); the array's otherwise."""
    with db.read() as cur:
        row = cur.execute(
            "SELECT min(interval_sec) FROM series WHERE array_id = ? AND source = ? "
            "AND category = ? AND subcategory = ? AND metric = ?",
            [array_id, key.source, key.category, key.subcategory, key.metric],
        ).fetchone()
    return int(row[0]) if row and row[0] else array_interval_sec(db, array_id)


def categories(db: Database, array_id: int, source: str = ET2) -> list[dict]:
    idle_sql, idle_params = _not_idle(db, array_id, source=source)
    with db.read() as cur:
        rows = cur.execute(
            f"""
            SELECT category,
                   count(DISTINCT subcategory) FILTER (subcategory <> '') AS subcategories,
                   count(DISTINCT (subcategory, object_id)) AS objects,
                   count(DISTINCT metric) AS metrics
            FROM series WHERE array_id = ? AND source = ?{idle_sql}
            GROUP BY category ORDER BY category
            """,
            [array_id, source, *idle_params],
        ).fetchall()
    return [
        {"category": c, "has_subcategories": s > 0, "objects": o, "metrics": m}
        for c, s, o, m in rows
    ]


def subcategories(db: Database, array_id: int, category: str, source: str = ET2) -> list[dict]:
    idle_sql, idle_params = _not_idle(db, array_id, category, source=source)
    with db.read() as cur:
        rows = cur.execute(
            f"""
            SELECT subcategory, count(DISTINCT object_id), count(DISTINCT metric)
            FROM series WHERE array_id = ? AND source = ? AND category = ?{idle_sql}
            GROUP BY subcategory ORDER BY subcategory
            """,
            [array_id, source, category, *idle_params],
        ).fetchall()
    return [{"subcategory": s, "objects": o, "metrics": m} for s, o, m in rows]


def metrics(
    db: Database, array_id: int, category: str, subcategory: str | None = None, source: str = ET2
) -> list[dict]:
    sql = """
        SELECT s.metric, any_value(c.unit), count(DISTINCT s.object_id)
        FROM series s
        LEFT JOIN metric_catalog c
            ON c.source = s.source AND c.category = s.category AND c.metric = s.metric
        WHERE s.array_id = ? AND s.source = ? AND s.category = ?
    """
    params: list = [array_id, source, category]
    if subcategory is not None:
        sql += " AND s.subcategory = ?"
        params.append(subcategory)
    idle_sql, idle_params = _not_idle(db, array_id, category, subcategory, "s", source)
    sql += idle_sql + " GROUP BY s.metric ORDER BY s.metric"
    params += idle_params
    with db.read() as cur:
        rows = cur.execute(sql, params).fetchall()
    out = [{"metric": m, "unit": u, "objects": n, "derived": False} for m, u, n in rows]
    # Derived metrics where both sources exist.
    counts: dict[str, int] = {}
    units: dict[str, str] = {}
    for d, _, n in derived.available(db, array_id, category, subcategory, source):
        counts[d.metric] = counts.get(d.metric, 0) + n
        units[d.metric] = d.unit
    out += [
        {"metric": m, "unit": units[m], "objects": n, "derived": True} for m, n in counts.items()
    ]
    return sorted(out, key=lambda r: r["metric"])


HOUR = 3600

# Aggregates over the rows of a samples CTE (see _samples): raw rows carry one sample, hourly
# rows carry their sum and count, so avg is the exact sample average across both tiers.
SAMPLE_AGG = {"avg": "sum(s) / sum(n)", "max": "max(mx)", "min": "min(mn)"}

# Per-bucket / per-range aggregate of a derived ratio: totals ratio for avg, per-row for max/min
# (a row is one raw sample or one hour).
RATIO_AGG = {
    "avg": "sum(num) / nullif(sum(den), 0)",
    "max": "max(num / nullif(den, 0))",
    "min": "min(num / nullif(den, 0))",
}


def _samples(
    name: str, where: str, params: list, start: datetime, end: datetime, hourly_only: bool
) -> tuple[str, list]:
    """CTE definitions ending in `<name>(object_id, ts, s, n, mx, mn, res)` for the series
    matching `where` (on `series s`) in [start, end]. res = 0 for a raw sample, 1 for an hour.

    hourly_only: read only metrics_hourly. Otherwise raw rows, plus the hourly rows of each series
    before its first raw row in the range: the part of the range whose raw rows retention removed.
    """
    ids = f"{name}_ids AS (SELECT s.id, s.object_id FROM series s WHERE {where})"
    hourly = f"""
        SELECT i.object_id, h.hour AS ts, h.v_avg * h.n AS s, h.n, h.v_max AS mx, h.v_min AS mn,
               1 AS res
        FROM metrics_hourly h JOIN {name}_ids i ON i.id = h.series_id
    """
    in_range = "h.hour BETWEEN date_trunc('hour', ?::TIMESTAMP) AND ?"
    if hourly_only:
        return f"{ids}, {name} AS ({hourly} WHERE {in_range})", [*params, start, end]
    sql = f"""
        {ids},
        {name}_r AS MATERIALIZED (
            SELECT m.series_id, i.object_id, m.ts, m.value
            FROM metrics m JOIN {name}_ids i ON i.id = m.series_id
            WHERE m.ts BETWEEN ? AND ?
        ),
        {name}_f AS (SELECT series_id, min(ts) AS first FROM {name}_r GROUP BY series_id),
        {name} AS (
            SELECT object_id, ts, value AS s, 1 AS n, value AS mx, value AS mn, 0 AS res
            FROM {name}_r
            UNION ALL
            {hourly} LEFT JOIN {name}_f f ON f.series_id = h.series_id
            WHERE {in_range} AND (f.first IS NULL OR h.hour + INTERVAL 1 HOUR <= f.first)
        )
    """
    return sql, [*params, start, end, start, end]


def _series_where(
    array_id: int,
    category: str,
    subcategory: str,
    metric: str,
    only: list[str] | None = None,
    q: str | None = None,
    source: str = ET2,
) -> tuple[str, list]:
    sql = (
        "s.array_id = ? AND s.source = ? AND s.category = ? AND s.subcategory = ? AND s.metric = ?"
    )
    params: list = [array_id, source, category, subcategory, metric]
    if only is not None:
        sql += f" AND s.object_id IN ({','.join('?' * len(only))})"
        params.extend(only)
    if q:
        sql += " AND s.object_id ILIKE ?"
        params.append(f"%{q}%")
    return sql, params


def _pairs_cte(
    d: derived.DerivedMetric,
    array_id: int,
    subcategory: str,
    start: datetime,
    end: datetime,
    only: list[str] | None = None,
    q: str | None = None,
    hourly_only: bool = False,
) -> tuple[str, list]:
    """`WITH ... pairs(object_id, ts, res, num, den)`: both sources joined on (object, ts, tier).
    num/den are sums (one raw sample, or an hour's total), so ratios of sums stay exact."""
    parts, params = [], []
    for name, metric in (("num_src", d.numerator), ("den_src", d.denominator)):
        where, wp = _series_where(array_id, d.category, subcategory, metric, only, q, d.source)
        sql, sp = _samples(name, where, wp, start, end, hourly_only)
        parts.append(sql)
        params += sp
    cte = f"""
        WITH {", ".join(parts)},
        pairs AS (
            SELECT object_id, ts, res, num_src.s AS num, den_src.s AS den
            FROM num_src JOIN den_src USING (object_id, ts, res)
        )
    """
    return cte, params


HEX_ID = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2})*$")
OBJECT_STATS = ("avg", "max")


def _segment_key(segment: str) -> tuple:
    if HEX_ID.match(segment):
        return (0, int(segment.replace(":", ""), 16), segment)
    if segment.isdigit():  # e.g. "2" next to hex-like "10": compare as numbers too
        return (0, int(segment), segment)
    parts = re.split(r"(\d+)", segment)
    return (1, tuple((0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in parts if p))


def natural_key(object_id: str) -> tuple:
    """Sort key: hex IDs (`00:00:1A`, `5F`) by number, others by digit runs (`CL2-A` < `CL10-A`).
    Compound IDs are compared segment by segment (`1-2/00:FE:0A` < `1-10/00:00:01`)."""
    return tuple(_segment_key(s) for s in object_id.split("/"))


def object_values(
    db: Database,
    array_id: int,
    key: SeriesKey,
    start: datetime,
    end: datetime,
    stat: str = "avg",
    only: list[str] | None = None,
    q: str | None = None,
) -> dict[str, float | None]:
    """`stat` of each object's values over [start, end], in display units."""
    if stat not in OBJECT_STATS:
        raise QueryError("stat must be avg or max")
    if only is not None and not only:
        return {}
    _, factor = unit_of(db, key.category, key.metric, key.source)
    dm = derived.find(key.category, key.metric, key.source)
    if dm is not None:
        cte, params = _pairs_cte(dm, array_id, key.subcategory, start, end, only, q)
        sql = f"{cte} SELECT object_id, {RATIO_AGG[stat]} * ? FROM pairs GROUP BY object_id"
    else:
        where, wp = _series_where(
            array_id, key.category, key.subcategory, key.metric, only, q, key.source
        )
        cte, params = _samples("src", where, wp, start, end, hourly_only=False)
        sql = f"WITH {cte} SELECT object_id, {SAMPLE_AGG[stat]} * ? FROM src GROUP BY object_id"
    with db.read() as cur:
        rows = cur.execute(sql, [*params, factor]).fetchall()
    return {o: (round(v, 3) if v is not None else None) for o, v in rows}


def objects(
    db: Database,
    array_id: int,
    category: str,
    subcategory: str = "",
    metric: str | None = None,
    q: str | None = None,
    limit: int = 1000,
    offset: int = 0,
    sort: str = "name",
    order: str | None = None,
    stat: str = "avg",
    start: datetime | None = None,
    end: datetime | None = None,
    source: str = ET2,
) -> dict:
    """One page of objects: `{total, objects: [{object, value}]}`; `total` counts all matches.

    sort=name: natural order (default asc). sort=value: `stat` over [start, end] (default desc),
    objects without data in the range last. `value` is set when `metric` and a range are given.
    """
    if sort not in ("name", "value"):
        raise QueryError("sort must be name or value")
    if order not in (None, "asc", "desc"):
        raise QueryError("order must be asc or desc")
    if stat not in OBJECT_STATS:
        raise QueryError("stat must be avg or max")
    if sort == "value" and not (metric and start and end):
        raise QueryError("sort=value needs metric and a time range")
    where = "array_id = ? AND source = ? AND category = ? AND subcategory = ?"
    params: list = [array_id, source, category, subcategory]
    dm = derived.find(category, metric, source) if metric else None
    if dm is not None:
        # Objects of a derived metric: those having both source metrics.
        where += " AND metric IN (?, ?)"
        params += [dm.numerator, dm.denominator]
    elif metric:
        where += " AND metric = ?"
        params.append(metric)
    if q:
        where += " AND object_id ILIKE ?"
        params.append(f"%{q}%")
    idle_sql, idle_params = _not_idle(db, array_id, category, subcategory, source=source)
    where += idle_sql
    params += idle_params
    having = " GROUP BY object_id HAVING count(DISTINCT metric) = 2" if dm else ""
    with db.read() as cur:
        ids = [
            r[0]
            for r in cur.execute(
                f"SELECT DISTINCT object_id FROM series WHERE {where}{having}", params
            ).fetchall()
        ]
    ids.sort(key=natural_key)
    key = SeriesKey(category, subcategory, metric or "", source)
    values: dict[str, float | None] = {}
    if sort == "value":
        values = object_values(db, array_id, key, start, end, stat, q=q)
        desc = order != "asc"
        with_data = [o for o in ids if values.get(o) is not None]
        with_data.sort(key=lambda o: values[o], reverse=desc)  # stable: ties keep natural order
        ids = with_data + [o for o in ids if values.get(o) is None]
    elif order == "desc":
        ids.reverse()
    page = ids[offset : offset + limit]
    if sort == "name" and metric and start and end:
        values = object_values(db, array_id, key, start, end, stat, only=page)
    return {
        "total": len(ids),
        "objects": [{"object": o, "value": values.get(o)} for o in page],
    }


def unit_of(
    db: Database, category: str, metric: str, source: str = ET2
) -> tuple[str | None, float]:
    """Display unit and factor (display = stored × factor) from the metric catalog."""
    dm = derived.find(category, metric, source)
    if dm is not None:
        return dm.unit, dm.factor
    with db.read() as cur:
        row = cur.execute(
            "SELECT unit, factor FROM metric_catalog "
            "WHERE source = ? AND category = ? AND metric = ?",
            [source, category, metric],
        ).fetchone()
    return (row[0], row[1]) if row else (None, 1.0)


def choose_bucket(interval_sec: int, start: datetime, end: datetime, max_points: int) -> int:
    span = max((end - start).total_seconds(), 0)
    need = max(interval_sec, math.ceil(span / max(max_points, 1)))
    for b in NICE_BUCKETS:
        if b >= need and b % interval_sec == 0:
            return b
    return max(need, NICE_BUCKETS[-1])


def series(
    db: Database,
    array_id: int,
    key: SeriesKey,
    objs: list[str],
    start: datetime,
    end: datetime,
    agg: str = "avg",
    max_points: int = 2000,
) -> dict:
    if agg not in ("avg", "max", "min"):
        raise QueryError("agg must be avg, max or min")
    if len(objs) > MAX_OBJECTS_PER_SERIES_REQUEST:
        raise QueryError(f"at most {MAX_OBJECTS_PER_SERIES_REQUEST} objects per request")
    if end < start:
        raise QueryError("'to' is before 'from'")
    interval = series_interval_sec(db, array_id, key)
    bucket = choose_bucket(interval, start, end, max_points)
    hourly_only = bucket >= HOUR
    unit, factor = unit_of(db, key.category, key.metric, key.source)
    points: dict[str, list] = {o: [] for o in objs}
    rows: list[tuple[str, datetime, float | None, int]] = []
    dm = derived.find(key.category, key.metric, key.source)
    if objs:
        if dm is not None:
            cte, params = _pairs_cte(
                dm, array_id, key.subcategory, start, end, objs, hourly_only=hourly_only
            )
            src, value = "pairs", RATIO_AGG[agg]
        else:
            where, wp = _series_where(
                array_id, key.category, key.subcategory, key.metric, objs, source=key.source
            )
            sql, params = _samples("src", where, wp, start, end, hourly_only)
            cte, src, value = f"WITH {sql}", "src", SAMPLE_AGG[agg]
        with db.read() as cur:
            rows = cur.execute(
                f"""
                {cte}
                SELECT object_id,
                       time_bucket(to_seconds(?), ts, TIMESTAMP '2000-01-01') AS b,
                       {value} * ?, max(res)
                FROM {src} GROUP BY object_id, b ORDER BY object_id, b
                """,
                [*params, bucket, factor],
            ).fetchall()
    hour_step = max(bucket, HOUR)
    raw_gap = timedelta(seconds=max(bucket, 2 * interval))
    last: dict[str, tuple[datetime, int]] = {}
    tiers: dict[int, list[datetime]] = {}
    for obj, b, v, res in rows:
        prev = last.get(obj)
        if prev is not None:
            pb, pres = prev
            gap = timedelta(seconds=hour_step) if pres else raw_gap
            if b - pb > gap:
                # Explicit break so the chart does not connect across missing data.
                step = hour_step if pres else bucket
                points[obj].append([(pb + timedelta(seconds=step)).isoformat(), None])
        points[obj].append([b.isoformat(), round(v, 3) if v is not None else None])
        last[obj] = (b, res)
        span = tiers.setdefault(res, [b, b])
        span[0], span[1] = min(span[0], b), max(span[1], b)
    resolution = [
        {
            "from": lo.isoformat(),
            "to": (hi + timedelta(seconds=hour_step if res else bucket)).isoformat(),
            "sec": hour_step if res else bucket,
            "tier": "hourly" if res else "raw",
        }
        for res, (lo, hi) in sorted(tiers.items(), key=lambda t: t[1][0])
    ]
    return {
        "bucket_sec": bucket,
        "interval_sec": interval,
        "agg": agg,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "unit": unit,
        "resolution": resolution,
        "series": [{"object": o, "points": points[o]} for o in objs],
    }
