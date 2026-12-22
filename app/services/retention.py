"""Two-tier retention: data is kept for a time after it was *loaded*, not by
its own timestamps, so an archive of a past period can be loaded and analyzed like a fresh one.
Raw samples stay PM_RAW_RETENTION_DAYS after their upload, hourly rollups
PM_HOURLY_RETENTION_DAYS (0 = keep forever). An upload expires when it finished before today's
midnight minus that many days; data is removed where no live upload of the array covers it
(raw: the sample's timestamp, hourly: any part of the hour), so data reloaded later stays.

Runs at startup and every PM_CLEANUP_INTERVAL_HOURS in a background thread, and on demand
(API, CLI, the "Run cleanup now" button).
"""

import logging
import threading
from datetime import datetime, timedelta

from app.config import Settings
from app.db.connection import Database

log = logging.getLogger(__name__)


def cutoffs(settings: Settings, now: datetime | None = None) -> dict[str, datetime | None]:
    """Uploads loaded (finished) before these times have expired for the tier; None = never."""
    today = (now or datetime.now()).replace(hour=0, minute=0, second=0, microsecond=0)

    def back(days: int) -> datetime | None:
        return today - timedelta(days=days) if days > 0 else None

    return {
        "raw": back(settings.raw_retention_days),
        "hourly": back(settings.hourly_retention_days),
    }


def purge_before(
    db: Database,
    before: datetime,
    tiers: tuple[str, ...] = ("raw", "hourly"),
    array_id: int | None = None,
    reason: str = "data deleted",
) -> dict[str, int]:
    """Delete data older than `before` from the given tiers, for one array or all.

    When the hourly tier is purged, the data is gone for good: series left without any rollup are
    dropped, uploads entirely before the cut are marked `deleted` (so the same file can be loaded
    again), and uploads crossing it start at the cut, which keeps the array's period truthful.
    """
    scope = (
        "" if array_id is None else " AND series_id IN (SELECT id FROM series WHERE array_id = ?)"
    )
    sp = [] if array_id is None else [array_id]
    out = {"raw_rows": 0, "hourly_rows": 0, "series": 0, "uploads": 0}
    with db.transaction() as cur:
        if "raw" in tiers:
            out["raw_rows"] = cur.execute(
                f"DELETE FROM metrics WHERE ts < ?{scope}", [before, *sp]
            ).fetchone()[0]
        if "hourly" in tiers:
            out["hourly_rows"] = cur.execute(
                f"DELETE FROM metrics_hourly WHERE hour + INTERVAL 1 HOUR <= ?{scope}",
                [before, *sp],
            ).fetchone()[0]
            arr = "" if array_id is None else " AND array_id = ?"
            out["series"] = cur.execute(
                "DELETE FROM series s WHERE NOT EXISTS "
                f"(SELECT 1 FROM metrics_hourly h WHERE h.series_id = s.id){arr}",
                sp,
            ).fetchone()[0]
            out["uploads"] = cur.execute(
                "UPDATE uploads SET status = 'deleted', error = ? "
                f"WHERE status IN ('done', 'partial') AND period_to < ?{arr}",
                [reason, before, *sp],
            ).fetchone()[0]
            cur.execute(
                "UPDATE uploads SET period_from = ? "
                f"WHERE status IN ('done', 'partial') AND period_from < ? AND period_to >= ?{arr}",
                [before, before, before, *sp],
            )
    return out


def checkpoint(db: Database) -> None:
    """Write deletions to the DB file so freed blocks are reused. Skipped while readers are busy."""
    with db.write_lock, db.read() as cur:
        try:
            cur.execute("CHECKPOINT")
        except Exception as exc:  # e.g. a long read in flight; the next run or shutdown catches up
            log.warning("checkpoint skipped: %s", exc)


LOADED_AT = "coalesce(finished_at, created_at)"


def _live_ranges(cur, array_id: int, cut: datetime) -> list[tuple[datetime, datetime]]:
    """Merged [period_from, period_to] of the array's uploads loaded at or after `cut`."""
    rows = cur.execute(
        "SELECT period_from, period_to FROM uploads "
        f"WHERE array_id = ? AND status IN ('done', 'partial') AND {LOADED_AT} >= ? "
        "AND period_from IS NOT NULL ORDER BY period_from",
        [array_id, cut],
    ).fetchall()
    merged: list[list[datetime]] = []
    for lo, hi in rows:
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return [(lo, hi) for lo, hi in merged]


def _expire_tier(cur, table: str, cut: datetime) -> int:
    """Delete rows of `table` (metrics | metrics_hourly) that no live upload covers."""
    if table == "metrics":
        cover = "ts BETWEEN ? AND ?"
    else:  # an hour is kept when any part of it lies in a live upload's period
        cover = "(hour <= ? AND hour + INTERVAL 1 HOUR > ?)"
    removed = 0
    arrays = cur.execute(
        "SELECT DISTINCT array_id FROM series WHERE array_id IN ("
        f"  SELECT array_id FROM uploads WHERE status IN ('done', 'partial') AND {LOADED_AT} < ?"
        "  UNION SELECT a.id FROM arrays a WHERE NOT EXISTS ("
        f"    SELECT 1 FROM uploads u WHERE u.array_id = a.id AND u.status IN ('done', 'partial')"
        f"    AND {LOADED_AT} >= ?))",
        [cut, cut],
    ).fetchall()
    for (array_id,) in arrays:
        ranges = _live_ranges(cur, array_id, cut)
        keep, params = "", []
        if ranges:
            keep = " AND NOT (" + " OR ".join([cover] * len(ranges)) + ")"
            for lo, hi in ranges:
                params += [lo, hi] if table == "metrics" else [hi, lo]
        removed += cur.execute(
            f"DELETE FROM {table} WHERE series_id IN (SELECT id FROM series WHERE array_id = ?)"
            f"{keep}",
            [array_id, *params],
        ).fetchone()[0]
    return removed


def run_cleanup(db: Database, settings: Settings, now: datetime | None = None) -> dict:
    """Apply both retention limits now. Returns the cutoffs (uploads loaded before them have
    expired for that tier) and what was removed."""
    cut = cutoffs(settings, now)
    result: dict = {"cutoffs": cut, "raw_rows": 0, "hourly_rows": 0, "series": 0, "uploads": 0}
    with db.transaction() as cur:
        if cut["raw"]:
            result["raw_rows"] += _expire_tier(cur, "metrics", cut["raw"])
        if cut["hourly"]:
            # The hourly tier holds the whole history: past it the data is gone for good.
            result["raw_rows"] += _expire_tier(cur, "metrics", cut["hourly"])
            result["hourly_rows"] += _expire_tier(cur, "metrics_hourly", cut["hourly"])
            result["series"] = cur.execute(
                "DELETE FROM series s WHERE NOT EXISTS "
                "(SELECT 1 FROM metrics_hourly h WHERE h.series_id = s.id) "
                "AND NOT EXISTS (SELECT 1 FROM metrics m WHERE m.series_id = s.id)"
            ).fetchone()[0]
            result["uploads"] = cur.execute(
                "UPDATE uploads SET status = 'deleted', error = 'removed by retention' "
                f"WHERE status IN ('done', 'partial') AND {LOADED_AT} < ?",
                [cut["hourly"]],
            ).fetchone()[0]
    if result["raw_rows"] or result["hourly_rows"]:
        checkpoint(db)
    result["finished_at"] = datetime.now()
    log.info(
        "Cleanup: uploads loaded before %s lose raw data, before %s all data: "
        "%d raw rows, %d hourly rows, %d series removed",
        cut["raw"] or "never",
        cut["hourly"] or "never",
        result["raw_rows"],
        result["hourly_rows"],
        result["series"],
    )
    return result


class CleanupScheduler:
    """Background thread: cleanup at startup, then every `interval_hours` (0 = disabled)."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.last: dict | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_now(self) -> dict:
        self.last = run_cleanup(self.db, self.settings)
        return self.last

    def start(self) -> None:
        if self.settings.cleanup_interval_hours <= 0:
            return
        self._thread = threading.Thread(target=self._loop, name="cleanup", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=60)
            self._thread = None

    def _loop(self) -> None:
        interval = self.settings.cleanup_interval_hours * 3600
        while not self._stop.is_set():
            try:
                self.run_now()
            except Exception:  # never let the thread die; retried at the next interval
                log.exception("cleanup failed")
            self._stop.wait(interval)
