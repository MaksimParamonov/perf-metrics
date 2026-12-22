from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.api.deps import DbDep, UploadsDep
from app.config import parse_categories
from app.ingest.detect import check_format
from app.services import deletion
from app.services import uploads as svc

router = APIRouter(prefix="/api", tags=["uploads"])


@router.post("/uploads")
def create_uploads(
    files: Annotated[list[UploadFile], File(description="One or more export archives")],
    service: UploadsDep,
    array_id: Annotated[int | None, Form()] = None,
    format: Annotated[str, Form(description="auto | et1 | et2")] = "auto",  # noqa: A002
    include: Annotated[
        str, Form(description="Categories to import although skipped by settings, e.g. LU")
    ] = "",
) -> dict:
    if not files:
        raise HTTPException(400, "No files")
    try:
        fmt = check_format(format)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    named = [(f.filename or "upload.zip", f.file) for f in files]
    return service.submit(named, array_id, fmt, parse_categories(include))


@router.get("/batches/{batch_id}")
def get_batch(batch_id: int, db: DbDep) -> dict:
    batch = svc.get_batch(db, batch_id)
    if batch is None:
        raise HTTPException(404, "Batch not found")
    return batch


@router.get("/uploads")
def list_uploads(db: DbDep, array_id: int | None = None) -> list[dict]:
    return svc.list_uploads(db, array_id=array_id)


@router.get("/uploads/{upload_id}")
def get_upload(upload_id: int, db: DbDep) -> dict:
    upload = svc.get_upload(db, upload_id)
    if upload is None:
        raise HTTPException(404, "Upload not found")
    return upload


@router.delete("/uploads/{upload_id}")
def delete_upload(upload_id: int, db: DbDep) -> dict:
    """Delete the array's data in the upload's period; the upload becomes `deleted`."""
    try:
        return deletion.delete_upload(db, upload_id)
    except deletion.NotFound as exc:
        raise HTTPException(404, "Upload not found") from exc
    except deletion.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
