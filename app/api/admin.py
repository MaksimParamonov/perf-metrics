from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.deps import DbDep
from app.services import deletion, retention, storage

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/db-size")
def db_size(request: Request) -> dict:
    """DB file + WAL size in bytes: cheap (no query), for the header badge on every page."""
    db_file, wal = storage.file_bytes(request.app.state.settings.db_file)
    return {"db_bytes": db_file + wal}


@router.get("/storage")
def storage_view(request: Request, db: DbDep) -> dict:
    """Retention settings, cutoffs, last cleanup, DB size (file, used, free) and rows, overall
    and per array (`arrays: {id: {raw_rows, hourly_rows, est_bytes}}`)."""
    settings = request.app.state.settings
    path = settings.db_file
    info = storage.storage_info(db, path)
    return {
        "raw_retention_days": settings.raw_retention_days,
        "hourly_retention_days": settings.hourly_retention_days,
        "cleanup_interval_hours": settings.cleanup_interval_hours,
        "cutoffs": retention.cutoffs(settings),  # uploads loaded before these have expired
        "last_cleanup": request.app.state.cleanup.last,
        "db_file": str(path),
        "db_bytes": info["file_bytes"] + info["wal_bytes"],
        **info,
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
