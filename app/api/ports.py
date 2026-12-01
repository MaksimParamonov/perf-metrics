"""Port link speeds per array: defaults per port type plus per-port overrides."""

from dataclasses import asdict

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.deps import DbDep
from app.services import arrays as arrays_svc
from app.services import ports as svc

router = APIRouter(prefix="/api/arrays/{array_id}", tags=["ports"])


class SettingsIn(BaseModel):
    default_type: str = "FC"
    fc_gbps: float | None = None
    iscsi_gbps: float | None = None
    iscsi_mbps_per_gbps: float = 100.0
    warn_pct: float = 80.0


class OverrideIn(BaseModel):
    ports: list[str]
    speed_gbps: float | None = None
    port_type: str | None = None


class ClearIn(BaseModel):
    ports: list[str]


def _check_array(db, array_id: int) -> None:
    if arrays_svc.get_array(db, array_id) is None:
        raise HTTPException(404, "Array not found")


@router.get("/port-speeds")
def get_port_speeds(array_id: int, db: DbDep) -> dict:
    """Array defaults and every port with its effective type, speed and line values (KB/s)."""
    _check_array(db, array_id)
    return svc.listing(db, array_id)


@router.put("/port-settings")
def put_port_settings(array_id: int, body: SettingsIn, db: DbDep) -> dict:
    _check_array(db, array_id)
    try:
        return asdict(svc.put_settings(db, array_id, svc.PortSettings(**body.model_dump())))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/port-speeds")
def put_port_speeds(array_id: int, body: OverrideIn, db: DbDep) -> dict:
    """Set the same speed and/or type on many ports in one action."""
    _check_array(db, array_id)
    if body.speed_gbps is None and body.port_type is None:
        raise HTTPException(422, "give speed_gbps and/or port_type (use clear to remove)")
    try:
        n = svc.set_overrides(db, array_id, body.ports, body.speed_gbps, body.port_type)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"updated": n}


@router.post("/port-speeds/clear")
def clear_port_speeds(array_id: int, body: ClearIn, db: DbDep) -> dict:
    _check_array(db, array_id)
    try:
        return {"cleared": svc.set_overrides(db, array_id, body.ports, None, None)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
