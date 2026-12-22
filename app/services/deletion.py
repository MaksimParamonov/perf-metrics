"""Manual deletion: a whole array, one upload's data, or everything before a date."""

from datetime import datetime

from app.db.connection import Database
from app.ingest.rollup import TOUCHED_DDL, rebuild_touched
from app.services.retention import checkpoint, purge_before


class NotFound(LookupError):
    pass


class Conflict(RuntimeError):
    pass


def delete_array(db: Database, array_id: int) -> dict[str, int]:
    """Remove the array with all its data, uploads and port settings."""
    with db.transaction() as cur:
        if not cur.execute("SELECT 1 FROM arrays WHERE id = ?", [array_id]).fetchone():
            raise NotFound(f"array {array_id} not found")
        busy = cur.execute(
            "SELECT count(*) FROM uploads "
            "WHERE array_id = ? AND status IN ('queued', 'processing')",
            [array_id],
        ).fetchone()[0]
        if busy:
            raise Conflict("uploads of this array are still being processed; try again later")
        ids = "(SELECT id FROM series WHERE array_id = ?)"
        out = {
            "raw_rows": cur.execute(
                f"DELETE FROM metrics WHERE series_id IN {ids}", [array_id]
            ).fetchone()[0],
            "hourly_rows": cur.execute(
                f"DELETE FROM metrics_hourly WHERE series_id IN {ids}", [array_id]
            ).fetchone()[0],
            "series": cur.execute("DELETE FROM series WHERE array_id = ?", [array_id]).fetchone()[
                0
            ],
        }
        cur.execute(
            "DELETE FROM upload_warnings WHERE upload_id IN "
            "(SELECT id FROM uploads WHERE array_id = ?)",
            [array_id],
        )
        out["uploads"] = cur.execute(
            "DELETE FROM uploads WHERE array_id = ?", [array_id]
        ).fetchone()[0]
        cur.execute("DELETE FROM port_speed_overrides WHERE array_id = ?", [array_id])
        cur.execute("DELETE FROM array_port_settings WHERE array_id = ?", [array_id])
        cur.execute("DELETE FROM arrays WHERE id = ?", [array_id])
    checkpoint(db)
    return out


def delete_upload(db: Database, upload_id: int) -> dict[str, int]:
    """Remove the array's data in the upload's period (from any upload: exports overlap) and
    mark the upload `deleted`, so the same file can be loaded again."""
    with db.transaction() as cur:
        row = cur.execute(
            "SELECT array_id, status, period_from, period_to, coalesce(source, 'et2') "
            "FROM uploads WHERE id = ?",
            [upload_id],
        ).fetchone()
        if row is None:
            raise NotFound(f"upload {upload_id} not found")
        array_id, status, lo, hi, source = row
        if status not in ("done", "partial"):
            raise Conflict(f"upload {upload_id} is {status}; only loaded uploads have data")
        out = {"raw_rows": 0, "hourly_rows": 0, "series": 0}
        if lo is not None:
            out["raw_rows"] = cur.execute(
                "DELETE FROM metrics WHERE ts BETWEEN ? AND ? "
                "AND series_id IN (SELECT id FROM series WHERE array_id = ? AND source = ?)",
                [lo, hi, array_id, source],
            ).fetchone()[0]
            hourly_before = cur.execute("SELECT count(*) FROM metrics_hourly").fetchone()[0]
            cur.execute(TOUCHED_DDL)
            cur.execute(
                "INSERT INTO touched SELECT DISTINCT source, category, subcategory, metric, ?, ? "
                "FROM series WHERE array_id = ? AND source = ?",
                [lo, hi, array_id, source],
            )
            rebuild_touched(cur, array_id, keep_edges=False)
            cur.execute("DROP TABLE IF EXISTS touched")
            hourly_after = cur.execute("SELECT count(*) FROM metrics_hourly").fetchone()[0]
            out["hourly_rows"] = hourly_before - hourly_after
            out["series"] = cur.execute(
                "DELETE FROM series s WHERE array_id = ? AND source = ? AND NOT EXISTS "
                "(SELECT 1 FROM metrics_hourly h WHERE h.series_id = s.id)",
                [array_id, source],
            ).fetchone()[0]
        cur.execute(
            "UPDATE uploads SET status = 'deleted', error = 'data deleted by user' WHERE id = ?",
            [upload_id],
        )
    checkpoint(db)
    return out


def delete_before(db: Database, before: datetime, array_id: int | None = None) -> dict[str, int]:
    """Remove raw and hourly data older than `before`, for one array or all."""
    if array_id is not None:
        with db.read() as cur:
            if not cur.execute("SELECT 1 FROM arrays WHERE id = ?", [array_id]).fetchone():
                raise NotFound(f"array {array_id} not found")
    out = purge_before(
        db, before, ("raw", "hourly"), array_id, reason=f"data before {before:%Y-%m-%d} deleted"
    )
    checkpoint(db)
    return out
