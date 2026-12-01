from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.deps import DbDep
from app.services import deletion, retention

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/storage")
def storage(request: Request, db: DbDep) -> dict:
    """Retention settings, cutoffs, last cleanup, DB file size and row counts per tier."""
    settings = request.app.state.settings
    path = settings.db_file
    wal = path.with_name(path.name + ".wal")
    with db.read() as cur:
        raw = cur.execute("SELECT count(*) FROM metrics").fetchone()[0]
        hourly = cur.execute("SELECT count(*) FROM metrics_hourly").fetchone()[0]
    return {
        "raw_retention_days": settings.raw_retention_days,
        "hourly_retention_days": settings.hourly_retention_days,
        "cleanup_interval_hours": settings.cleanup_interval_hours,
        "cutoffs": retention.cutoffs(settings),
        "last_cleanup": request.app.state.cleanup.last,
        "db_file": str(path),
        "db_bytes": (path.stat().st_size if path.exists() else 0)
        + (wal.stat().st_size if wal.exists() else 0),
        "raw_rows": raw,
        "hourly_rows": hourly,
    }


@router.post("/retention")
def run_retention(request: Request) -> dict:
    """Run the retention cleanup now; returns the cutoffs and rows removed per tier."""
    return request.app.state.cleanup.run_now()


class PurgeRequest(BaseModel):
    before: datetime
    array_id: int | None = None


@router.post("/purge")
def purge(body: PurgeRequest, db: DbDep) -> dict:
    """Delete raw and hourly data older than `before`, for one array or all arrays."""
    try:
        return deletion.delete_before(db, body.before.replace(tzinfo=None), body.array_id)
    except deletion.NotFound as exc:
        raise HTTPException(404, "Array not found") from exc
