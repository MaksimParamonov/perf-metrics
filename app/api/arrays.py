from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import DbDep, ThresholdsDep, VisibilityDep
from app.services import arrays as svc
from app.services import deletion, ports, query, thresholds, visibility

router = APIRouter(prefix="/api", tags=["arrays"])

SOURCES = ("et2", "et1")
# Export format of the data asked for; et2 keeps old clients working.
SourceDep = Annotated[str, Query(pattern="^(et1|et2)$", description="Export format: et2 | et1")]


@router.get("/arrays")
def list_arrays(db: DbDep) -> list[dict]:
    return svc.list_arrays(db)


def _array(db: DbDep, array_id: int) -> dict:
    arr = svc.get_array(db, array_id)
    if arr is None:
        raise HTTPException(404, "Array not found")
    return arr


@router.get("/arrays/{array_id}")
def get_array(array_id: int, db: DbDep) -> dict:
    arr = _array(db, array_id)
    arr["interval_sec"] = query.array_interval_sec(db, array_id)
    arr["sources"] = query.sources(db, array_id)
    return arr


@router.delete("/arrays/{array_id}")
def delete_array(array_id: int, db: DbDep) -> dict:
    """Delete the array with all its data, uploads and settings. 409 while its uploads run."""
    try:
        return deletion.delete_array(db, array_id)
    except deletion.NotFound as exc:
        raise HTTPException(404, "Array not found") from exc
    except deletion.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/arrays/{array_id}/categories")
def categories(array_id: int, db: DbDep, source: SourceDep = "et2") -> list[dict]:
    _array(db, array_id)
    return query.categories(db, array_id, source)


@router.get("/arrays/{array_id}/subcategories")
def subcategories(array_id: int, category: str, db: DbDep, source: SourceDep = "et2") -> list[dict]:
    _array(db, array_id)
    return query.subcategories(db, array_id, category, source)


@router.get("/arrays/{array_id}/metrics")
def metrics(
    array_id: int,
    category: str,
    db: DbDep,
    cfg: VisibilityDep,
    subcategory: str | None = None,
    source: SourceDep = "et2",
) -> list:
    """All metrics of the category/subcategory with their effective `visible` flag."""
    _array(db, array_id)
    rows = query.metrics(db, array_id, category, subcategory, source)
    ovr = visibility.overrides(db, source)
    for row in rows:
        key = (category, subcategory or "", row["metric"])
        row["visible"] = visibility.effective(cfg, ovr, key, source)[0]
    return rows


@router.get("/arrays/{array_id}/objects")
def objects(
    array_id: int,
    category: str,
    db: DbDep,
    subcategory: str = "",
    metric: str | None = None,
    q: str | None = None,
    limit: Annotated[int, Query(ge=1, le=10000)] = 1000,
    offset: Annotated[int, Query(ge=0)] = 0,
    sort: str = "name",
    order: str | None = None,
    stat: str = "avg",
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    source: SourceDep = "et2",
) -> dict:
    """Paged, searchable, sortable object list. `value` = `stat` of the metric over from..to
    (default: full period); `sort=value` orders by it (default desc), `sort=name` is natural."""
    arr = _array(db, array_id)
    start = (from_ or arr["data_from"]) if metric else None
    end = (to or arr["data_to"]) if metric else None
    try:
        return query.objects(
            db, array_id, category, subcategory, metric, q, limit, offset,
            sort, order, stat,
            start.replace(tzinfo=None) if start else None,
            end.replace(tzinfo=None) if end else None,
            source,
        )  # fmt: skip
    except query.QueryError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/arrays/{array_id}/series")
def series(
    array_id: int,
    category: str,
    metric: str,
    objects: str,
    db: DbDep,
    thr: ThresholdsDep,
    subcategory: str = "",
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    agg: str = "avg",
    max_points: Annotated[int, Query(ge=2, le=20000)] = 2000,
    source: SourceDep = "et2",
) -> dict:
    """`objects`: object IDs joined by '|' (IDs contain '/', ':' and spaces, never '|').
    Missing `from`/`to` default to the array's full period. `threshold`: the metric's warning/alert
    rule or null; Port transfer rates also carry each port's `link` (bandwidth line, KB/s)."""
    arr = _array(db, array_id)
    start = from_ or arr["data_from"]
    end = to or arr["data_to"]
    if start is None or end is None:
        raise HTTPException(404, "Array has no data")
    objs = [o for o in objects.split("|") if o]
    try:
        body = query.series(
            db,
            array_id,
            query.SeriesKey(category, subcategory, metric, source),
            objs,
            start.replace(tzinfo=None),
            end.replace(tzinfo=None),
            agg,
            max_points,
        )
    except query.QueryError as exc:
        raise HTTPException(400, str(exc)) from exc
    body["source"] = source
    # Threshold rules and port link speeds are defined for ET2 metric names.
    body["threshold"] = thresholds.lookup(db, thr, category, metric) if source == "et2" else None
    if source == "et2" and ports.applies(category, metric):
        links = ports.links(db, array_id, objs)
        for s in body["series"]:
            s["link"] = links[s["object"]]
    return body
