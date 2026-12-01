# Configuration

All settings are environment variables with the prefix `PM_`. They can also go in a `.env` file in the folder
you start the app from. Copy `.env.example` to `.env` as a starting point. Every setting is optional.

Restart the app after a change.

| Variable | Default | Meaning | Example |
|---|---|---|---|
| `PM_DATA_DIR` | `data` (relative to the start folder) | Folder for the DB file and temporary upload files (`incoming/`) | `PM_DATA_DIR=/srv/perf-metrics` |
| `PM_DB_PATH` | `$PM_DATA_DIR/metrics.duckdb` | DB file, if it should live elsewhere | `PM_DB_PATH=D:\perf\metrics.duckdb` |
| `PM_RAW_RETENTION_DAYS` | `14` | Days of per-minute data to keep. `0` = keep forever | `PM_RAW_RETENTION_DAYS=30` |
| `PM_HOURLY_RETENTION_DAYS` | `365` | Days of hourly data (avg/min/max) to keep. `0` = keep forever | `PM_HOURLY_RETENTION_DAYS=0` |
| `PM_CLEANUP_INTERVAL_HOURS` | `24` | Hours between automatic cleanups; one also runs at startup. `0` = no automatic cleanup (run it by hand) | `PM_CLEANUP_INTERVAL_HOURS=6` |
| `PM_MAX_UPLOAD_MB` | `2048` | Largest accepted upload file | `PM_MAX_UPLOAD_MB=4096` |
| `PM_MAX_EXTRACT_MB` | `8192` | Largest total unpacked size of one archive (protects against zip bombs) | `PM_MAX_EXTRACT_MB=16384` |
| `PM_MAX_ARCHIVE_ENTRIES` | `20000` | Most entries in one archive | `PM_MAX_ARCHIVE_ENTRIES=50000` |
| `PM_SKIP_CATEGORIES` | `LU` | Comma-separated category folders not loaded. Empty = load everything | `PM_SKIP_CATEGORIES=LU,PortError` |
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

Cutoffs are counted in whole days back from today's midnight (server local time). With the defaults, raw data
older than 14 days and hourly data older than 365 days are removed. `0` keeps a tier forever. See
[maintenance.md](maintenance.md) for how cleanup works and how to run it by hand.

Note: archives older than the raw retention can still be uploaded. Their hourly data is kept; the raw part is
removed by the next cleanup.

## Chart defaults (YAML files)

- `config/metrics.yaml`: which metrics are shown by default in each category; the rest are under "Show all".
- `config/thresholds.yaml`: default warning (yellow) and alert (red) lines, e.g. response time 10/20 ms,
  MPU utilization 40/80 %.

Both files describe their format at the top. Changes made in the UI ("Metrics…", "Thresholds…",
"Port speeds…") are stored in the database on top of these defaults and survive upgrades. The Metrics and
Thresholds dialogs can export the effective settings in the YAML format of these files.
