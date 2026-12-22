"""FastAPI application entry point."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api import admin, arrays, ports, thresholds, uploads, visibility
from app.config import Settings, get_settings
from app.db.connection import Database
from app.services import derived
from app.services import thresholds as thresholds_svc
from app.services import visibility as visibility_svc
from app.services.retention import CleanupScheduler
from app.services.uploads import UploadService
from app.web import pages

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

STATIC_DIR = Path(__file__).parent / "web" / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        db = Database(settings.db_file, settings.duckdb_memory_limit or None)
        cfg = visibility_svc.load_config(settings.metrics_config)
        known: dict[str, dict[str, set[str]]] = {"et1": {}, "et2": {}}
        with db.read() as cur:
            for source, category, metric in cur.execute(
                "SELECT source, category, metric FROM metric_catalog"
            ).fetchall():
                known.setdefault(source, {}).setdefault(category, set()).add(metric)
        for category, names in derived.names_by_category().items():
            if category in known["et2"]:  # only where data exists, else all would be "missing"
                known["et2"][category].update(names)
        for source in ("et2", "et1"):
            visibility_svc.check_known_metrics(cfg, known[source], source)
        app.state.visibility = cfg
        app.state.thresholds = thresholds_svc.load_config(settings.thresholds_config)
        service = UploadService(db, settings)
        app.state.settings = settings
        app.state.db = db
        app.state.uploads = service
        service.start()
        cleanup = CleanupScheduler(db, settings)
        app.state.cleanup = cleanup
        cleanup.start()
        try:
            yield
        finally:
            cleanup.stop()
            service.stop()
            db.close()

    app = FastAPI(title="Perf Metrics Viewer", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(uploads.router)
    app.include_router(arrays.router)
    app.include_router(visibility.router)
    app.include_router(thresholds.router)
    app.include_router(ports.router)
    app.include_router(admin.router)
    app.include_router(pages.router)
    return app


app = create_app()
