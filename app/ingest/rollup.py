"""Hourly rollups: `metrics_hourly` is rebuilt from raw rows for the hours an upload
touched, inside the ingest transaction, so it stays correct for overlapping or out-of-order uploads.

Raw rows may already be gone (retention) next to the upload's range, so only hours the upload
fully covers are cleared unconditionally; at the edges an hour is replaced only when raw rows exist.
"""

import duckdb

TOUCHED_DDL = """
CREATE OR REPLACE TEMP TABLE touched (
    source VARCHAR, category VARCHAR, subcategory VARCHAR, metric VARCHAR,
    lo TIMESTAMP, hi TIMESTAMP
)
"""


def rebuild_touched(cur: duckdb.DuckDBPyConnection, array_id: int, keep_edges: bool = True) -> None:
    """Recompute the hours of the ranges in temp table `touched` for one array.
    keep_edges=False also clears edge hours without raw rows (deleting a range's data)."""
    cur.execute(
        """
        CREATE OR REPLACE TEMP TABLE touched_hours AS
        SELECT source, category, subcategory, metric, min(lo) AS lo, max(hi) AS hi,
               date_trunc('hour', min(lo)) AS h_lo, date_trunc('hour', max(hi)) AS h_hi
        FROM touched GROUP BY ALL
        """
    )
    cur.execute(
        """
        CREATE OR REPLACE TEMP TABLE new_hours AS
        SELECT m.series_id, date_trunc('hour', m.ts) AS hour,
               avg(m.value) AS v_avg, min(m.value) AS v_min, max(m.value) AS v_max,
               count(*) AS n
        FROM metrics m
        JOIN series s ON s.id = m.series_id
        JOIN touched_hours r ON s.source = r.source AND s.category = r.category
             AND s.subcategory = r.subcategory AND s.metric = r.metric
        WHERE s.array_id = ? AND m.ts >= r.h_lo AND m.ts < r.h_hi + INTERVAL 1 HOUR
        GROUP BY ALL
        """,
        [array_id],
    )
    cleared = (
        "h.hour >= r.lo AND h.hour + INTERVAL 1 HOUR <= r.hi"
        if keep_edges
        else "h.hour BETWEEN r.h_lo AND r.h_hi"
    )
    cur.execute(
        f"""
        DELETE FROM metrics_hourly h USING series s, touched_hours r
        WHERE h.series_id = s.id AND s.array_id = ?
          AND s.source = r.source AND s.category = r.category
          AND s.subcategory = r.subcategory AND s.metric = r.metric
          AND {cleared}
        """,
        [array_id],
    )
    cur.execute(
        """
        DELETE FROM metrics_hourly h USING new_hours n
        WHERE h.series_id = n.series_id AND h.hour = n.hour
        """
    )
    cur.execute(
        "INSERT INTO metrics_hourly SELECT series_id, hour, v_avg, v_min, v_max, n FROM new_hours"
    )
    cur.execute("DROP TABLE IF EXISTS new_hours")
    cur.execute("DROP TABLE IF EXISTS touched_hours")
