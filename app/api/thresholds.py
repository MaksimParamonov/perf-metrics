"""Threshold line settings: YAML defaults plus DB overrides, for all arrays."""

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from app.api.deps import DbDep, ThresholdsDep
from app.services import thresholds as svc

router = APIRouter(prefix="/api/thresholds", tags=["thresholds"])


class RuleIn(BaseModel):
    category: str
    metric: str
    warning: float | None = None
    alert: float | None = None
    direction: str = "above"


@router.get("")
def get_thresholds(db: DbDep, cfg: ThresholdsDep) -> list[dict]:
    """Effective rules; `source` = file | custom."""
    return svc.listing(db, cfg)


@router.put("")
def put_thresholds(rules: list[RuleIn], db: DbDep, cfg: ThresholdsDep) -> dict:
    """Replace the effective rule set. Only differences from the file are stored."""
    parsed = [svc.Rule(r.category.strip(), r.metric.strip(), r.warning, r.alert, r.direction)
              for r in rules]  # fmt: skip
    try:
        return {"overrides": svc.replace_all(db, cfg, parsed)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/reset")
def reset_thresholds(db: DbDep) -> dict:
    return {"removed": svc.reset(db)}


@router.get("/export.yaml")
def export_thresholds(db: DbDep, cfg: ThresholdsDep) -> Response:
    return Response(
        svc.export_yaml(db, cfg),
        media_type="application/x-yaml",
        headers={"Content-Disposition": 'attachment; filename="thresholds.yaml"'},
    )
