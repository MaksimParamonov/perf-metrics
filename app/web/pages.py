"""HTML page routes."""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.services import arrays as arrays_svc

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def _fmt_ts(value) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else "—"


templates.env.filters["ts"] = _fmt_ts

router = APIRouter(include_in_schema=False)


@router.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    arrays = arrays_svc.list_arrays(request.app.state.db)
    return templates.TemplateResponse(request, "arrays.html", {"arrays": arrays})


@router.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request) -> HTMLResponse:
    arrays = arrays_svc.list_arrays(request.app.state.db)
    return templates.TemplateResponse(request, "upload.html", {"arrays": arrays})


@router.get("/arrays/{array_id}", response_class=HTMLResponse)
def array_page(request: Request, array_id: int) -> HTMLResponse:
    arr = arrays_svc.get_array(request.app.state.db, array_id)
    if arr is None:
        raise HTTPException(404, "Array not found")
    settings = request.app.state.settings
    return templates.TemplateResponse(
        request, "array.html", {"array": arr, "topn_threshold": settings.topn_threshold}
    )
