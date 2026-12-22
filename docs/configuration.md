# Configuration

All settings are environment variables with the prefix `PM_`. They can also go in a `.env` file in the folder
you start the app from. Copy `.env.example` to `.env` as a starting point. Every setting is optional.

Restart the app after a change.

| Variable | Default | Meaning | Example |
|---|---|---|---|
| `PM_DATA_DIR` | `data` (relative to the start folder) | Folder for the DB file and temporary upload files (`incoming/`) | `PM_DATA_DIR=/srv/perf-metrics` |
| `PM_DB_PATH` | `$PM_DATA_DIR/metrics.duckdb` | DB file, if it should live elsewhere | `PM_DB_PATH=D:\perf\metrics.duckdb` |
| `PM_RAW_RETENTION_DAYS` | `14` | Days to keep per-minute data after its upload. `0` = keep forever | `PM_RAW_RETENTION_DAYS=30` |
| `PM_HOURLY_RETENTION_DAYS` | `365` | Days to keep hourly data (avg/min/max) after its upload. `0` = keep forever | `PM_HOURLY_RETENTION_DAYS=0` |
| `PM_CLEANUP_INTERVAL_HOURS` | `24` | Hours between automatic cleanups; one also runs at startup. `0` = no automatic cleanup (run it by hand) | `PM_CLEANUP_INTERVAL_HOURS=6` |
| `PM_MAX_UPLOAD_MB` | `2048` | Largest accepted upload file | `PM_MAX_UPLOAD_MB=4096` |
| `PM_MAX_EXTRACT_MB` | `8192` | Largest total unpacked size of one archive (protects against zip bombs). A full one-day Export Tool 1 export is about 3.2 GB unpacked | `PM_MAX_EXTRACT_MB=16384` |
| `PM_MAX_ARCHIVE_ENTRIES` | `20000` | Most entries in one archive, nested zips included (a full Export Tool 1 export has about 2,100) | `PM_MAX_ARCHIVE_ENTRIES=50000` |
| `PM_DUCKDB_MEMORY_LIMIT` | `8GB` | Memory the database may use; beyond it, it writes temporary files next to the DB. Empty = 80% of RAM, which a large import can exhaust | `PM_DUCKDB_MEMORY_LIMIT=4GB` |
| `PM_SKIP_CATEGORIES` | `LU` | Export Tool 2: comma-separated category folders not loaded. Empty = load everything | `PM_SKIP_CATEGORIES=LU,PortError` |
| `PM_ET1_SKIP_CATEGORIES` | `LU,PhyLDEV,PhyProcDetail,RCLU,URLU,RCLDEV,URLDEV` | Export Tool 1: categories not loaded (not even unpacked). `PhyProcDetail` holds text and is never loaded | `PM_ET1_SKIP_CATEGORIES=PhyLDEV,PhyProcDetail` |
| `PM_TOPN_THRESHOLD` | `10` | Metrics with more objects than this get the object picker (search, paging, sort by value, "Select top N") | `PM_TOPN_THRESHOLD=20` |
| `PM_METRICS_CONFIG` | `config/metrics.yaml` in the app folder | Default visible metrics per category | `PM_METRICS_CONFIG=/etc/perf-metrics/metrics.yaml` |
| `PM_THRESHOLDS_CONFIG` | `config/thresholds.yaml` in the app folder | Default warning/alert lines per metric | `PM_THRESHOLDS_CONFIG=/etc/perf-metrics/thresholds.yaml` |

`PM_HOST` and `PM_PORT` appear in `.env.example`, but the app does not read them at present. Set the address
and port on the `uvicorn` command instead (see [running.md](running.md)).

## Retention

Data is stored twice:

- **Raw:** every sample as exported (1 per minute). Used for detailed charts of recent days.
- **Hourly:** average, minimum, maximum and sample count per hour. Used for long ranges and for days whose raw
  data has been removed.

Charts combine both automatically. The panel shows the resolution used, e.g. `1 h + 1 min`.

Retention counts from **when an archive was uploaded**, not from the dates inside it, in whole days back from
today's midnight (server local time). With the defaults, an upload's raw data is removed 14 days after the upload
and its hourly data after 365 days. `0` keeps a tier forever. See [maintenance.md](maintenance.md) for how cleanup
works and how to run it by hand.

So an archive of a past period can be uploaded and analyzed like a fresh one. Data that a newer upload also covers
stays as long as that upload is kept. Once an upload's raw data is removed, the same file can be uploaded again to
get the 1-minute data back.

## Skipping categories for one upload

A category in a skip list can still be loaded for one upload: **Include LU** in the upload form, `include=LU` in the
API, `--include LU` in the CLI. Use it, for example, to check load skew across ports with Export Tool 1 LU data
(it is far larger than the rest of the export and takes much longer to load).

## Chart defaults (YAML files)

- `config/metrics.yaml`: which metrics are shown by default in each category; the rest are under "Show all".
- `config/thresholds.yaml`: default warning (yellow) and alert (red) lines, e.g. response time 10/20 ms,
  MPU utilization 40/80 %.

Both files describe their format at the top. Changes made in the UI ("Metrics…", "Thresholds…",
"Port speeds…") are stored in the database on top of these defaults and survive upgrades. The Metrics and
Thresholds dialogs can export the effective settings in the YAML format of these files.
