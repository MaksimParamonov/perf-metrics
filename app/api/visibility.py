"""Metric visibility settings: YAML defaults plus DB overrides, for all arrays."""

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import DbDep, VisibilityDep
from app.services import visibility as svc

router = APIRouter(prefix="/api/metric-visibility", tags=["metric visibility"])


Source = Annotated[str, Query(pattern="^(et1|et2)$", description="Export format: et2 | et1")]


class VisibilityItem(BaseModel):
    category: str
    subcategory: str = ""
    metric: str
    visible: bool


class ResetRequest(BaseModel):
    category: str | None = None
    subcategory: str | None = None
    format: str = Field("et2", pattern="^(et1|et2)$")  # export format


@router.get("")
def get_visibility(
    db: DbDep,
    cfg: VisibilityDep,
    category: str | None = None,
    subcategory: str | None = None,
    format: Source = "et2",  # noqa: A002
) -> list[dict]:
    """Effective visibility of one export format (`format`); each row's `source` is where the
    value comes from: override | file | default (hidden)."""
    return svc.listing(db, cfg, category, subcategory, source=format)


@router.put("")
def put_visibility(
    items: list[VisibilityItem],
    db: DbDep,
    cfg: VisibilityDep,
    format: Source = "et2",  # noqa: A002
) -> dict:
    """Batch update of one export format. Overrides equal to the file default are dropped."""
    return {"updated": svc.set_many(db, cfg, [i.model_dump() for i in items], format)}


@router.post("/reset")
def reset_visibility(db: DbDep, req: ResetRequest | None = None) -> dict:
    """Remove overrides of one category (optionally one subcategory), or all when empty."""
    req = req or ResetRequest()
    return {"removed": svc.reset(db, req.category, req.subcategory, req.format)}


@router.get("/export.yaml")
def export_visibility(db: DbDep, cfg: VisibilityDep) -> Response:
    return Response(
        svc.export_yaml(db, cfg),
        media_type="application/x-yaml",
        headers={"Content-Disposition": 'attachment; filename="metrics.yaml"'},
    )
