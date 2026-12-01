"""Metric visibility settings: YAML defaults plus DB overrides, for all arrays."""

from fastapi import APIRouter
from fastapi.responses import Response
from pydantic import BaseModel

from app.api.deps import DbDep, VisibilityDep
from app.services import visibility as svc

router = APIRouter(prefix="/api/metric-visibility", tags=["metric visibility"])


class VisibilityItem(BaseModel):
    category: str
    subcategory: str = ""
    metric: str
    visible: bool


class ResetRequest(BaseModel):
    category: str | None = None
    subcategory: str | None = None


@router.get("")
def get_visibility(
    db: DbDep, cfg: VisibilityDep, category: str | None = None, subcategory: str | None = None
) -> list[dict]:
    """Effective visibility; `source` = override | file | default (hidden)."""
    return svc.listing(db, cfg, category, subcategory)


@router.put("")
def put_visibility(items: list[VisibilityItem], db: DbDep, cfg: VisibilityDep) -> dict:
    """Batch update. Overrides equal to the file default are dropped instead of stored."""
    return {"updated": svc.set_many(db, cfg, [i.model_dump() for i in items])}


@router.post("/reset")
def reset_visibility(db: DbDep, req: ResetRequest | None = None) -> dict:
    """Remove overrides of one category (optionally one subcategory), or all when empty."""
    req = req or ResetRequest()
    return {"removed": svc.reset(db, req.category, req.subcategory)}


@router.get("/export.yaml")
def export_visibility(db: DbDep, cfg: VisibilityDep) -> Response:
    return Response(
        svc.export_yaml(db, cfg),
        media_type="application/x-yaml",
        headers={"Content-Disposition": 'attachment; filename="metrics.yaml"'},
    )
