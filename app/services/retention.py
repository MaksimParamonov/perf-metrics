"""Two-tier retention: raw samples are kept PM_RAW_RETENTION_DAYS, hourly
rollups PM_HOURLY_RETENTION_DAYS (0 = keep forever). Counted in whole days back from today's
midnight, so the cut falls on an hour boundary and the raw/hourly seam is clean.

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
    """Rows older than these timestamps are removed; None = kept forever."""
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
                f"WHERE status = 'done' AND period_to < ?{arr}",
                [reason, before, *sp],
            ).fetchone()[0]
            cur.execute(
                "UPDATE uploads SET period_from = ? "
                f"WHERE status = 'done' AND period_from < ? AND period_to >= ?{arr}",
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


def run_cleanup(db: Database, settings: Settings, now: datetime | None = None) -> dict:
    """Apply both retention limits now. Returns the cutoffs and what was removed."""
    cut = cutoffs(settings, now)
    result: dict = {"cutoffs": cut, "raw_rows": 0, "hourly_rows": 0, "series": 0, "uploads": 0}
    if cut["raw"]:
        result["raw_rows"] += purge_before(db, cut["raw"], ("raw",))["raw_rows"]
    if cut["hourly"]:
        r = purge_before(db, cut["hourly"], ("raw", "hourly"), reason="removed by retention")
        for k in ("raw_rows", "hourly_rows", "series", "uploads"):
            result[k] += r[k]
    if result["raw_rows"] or result["hourly_rows"]:
        checkpoint(db)
    result["finished_at"] = datetime.now()
    log.info(
        "Cleanup: raw before %s, hourly before %s: %d raw rows, %d hourly rows, %d series removed",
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
