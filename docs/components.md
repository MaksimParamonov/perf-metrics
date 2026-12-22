# Components

## Stack

| Part | Choice | Why |
|---|---|---|
| Language | Python 3.12 | Good CSV and data tooling, runs on every OS |
| Dependencies | [uv](https://docs.astral.sh/uv/), `pyproject.toml`, `uv.lock` | One command (`uv sync`) gives the same versions everywhere; uv also installs Python |
| Web server and API | FastAPI + Uvicorn | Small, typed API with built-in docs at `/docs` |
| Pages | Jinja2 templates + plain JavaScript | No frontend build, no Node.js |
| Charts | Apache ECharts, bundled in `app/web/static/echarts.min.js` | Handles large series, zoom and synced cursors; works offline (no CDN) |
| Database | DuckDB, one file | Columnar and fast for time aggregations over tens of millions of rows; no server to run; back up or move by copying one file |
| Tests, lint | pytest, ruff | |

DuckDB allows only **one process** to open the file for writing. So the app runs as one Uvicorn process,
and the command line tools need the server stopped.

## Architecture

```mermaid
flowchart LR
    B[Browser<br/>pages + ECharts] -- HTTP --> API[FastAPI app]
    CLI[Command line<br/>python -m app.cli] --> SVC
    API --> SVC[Services<br/>query, uploads, retention, deletion]
    SVC --> Q[Upload queue<br/>one worker thread]
    Q --> ING[Ingest<br/>safe unzip, parse CSV, load]
    ING --> DB[(DuckDB file<br/>data/metrics.duckdb)]
    SVC --> DB
    CL[Cleanup thread<br/>startup + every 24 h] --> DB
```

Upload path:

1. The browser sends one or more archives. Each file is saved to `data/incoming/`, and its SHA-256 is computed.
   A file already loaded is marked **Skipped**.
2. One worker loads files one at a time. The archive is unpacked into a temp folder with safety checks
   (path traversal, symlinks, size and entry limits, nested zip/gzip).
3. The array is identified from `export_metadata` (serial number and model).
4. Every metric CSV is read by DuckDB into a staging table. Then, in one transaction, the upload's time range
   replaces what was stored for those series. That is why overlapping exports never duplicate points.
5. Hourly rollups (average, min, max, sample count) are rebuilt for the hours the upload touched.
6. Temp files are removed.

Chart path: the browser asks for one metric and a set of objects over a time range. The server picks a bucket
size so a chart gets at most ~2000 points. It reads per-minute data where it still exists and hourly rollups for
older or long ranges, and returns one continuous series per object. Zooming in fetches finer data.

## Code layout

```
app/
  main.py            app setup, startup and shutdown
  config.py          settings (PM_* environment variables)
  cli.py             command line: import, stats, profile, retention, delete-*, purge, compact
  api/               HTTP endpoints
  db/                connection, schema migrations, compact
  ingest/            archive extraction, format detection, metadata, CSV parsers (Export Tool 1 and 2), loader, hourly rollups, units
  services/          queries, upload queue, retention, deletion, thresholds, port speeds
  web/               page templates and static files (JS, CSS, ECharts)
config/
  metrics.yaml       default visible metrics per category
  thresholds.yaml    default warning/alert lines
tests/               pytest suite; tests/fixtures holds small synthetic exports
```

## Database

| Table | Contents |
|---|---|
| `arrays` | One row per array (serial, model, display name) |
| `series` | One row per (array, category, subcategory, metric, object) |
| `metrics` | Per-minute samples `(series_id, ts, value)`; kept `PM_RAW_RETENTION_DAYS` |
| `metrics_hourly` | Hourly `avg`, `min`, `max` and count per series; kept `PM_HOURLY_RETENTION_DAYS` |
| `uploads`, `batches`, `upload_warnings` | Upload history, status and warnings |
| `metric_catalog` | Units per metric |
| `metric_visibility`, `threshold_overrides`, `array_port_settings`, `port_speed_overrides` | Settings changed in the UI |

The schema is created and upgraded automatically at startup.
