# Troubleshooting

## Starting

**`uv: command not found` / `'uv' is not recognized`**
Open a new terminal after installing uv, so the updated `PATH` is picked up.

**`address already in use` / `[Errno 10048]` / `[WinError 10013]`**
Another program uses port 8000. Start on another port: `uv run uvicorn app.main:app --port 8080`.

**`IO Error: Could not set lock on file ... metrics.duckdb`**
Another process has the DB file open: a second copy of the app, or a CLI command. Only one process can use
the file. Stop the other one. On Linux, `lsof data/metrics.duckdb` shows which process holds it.

**CLI: `Cannot open ... Is the web server running? Stop it first.`**
The CLI opens the DB file directly. Stop the server, run the command, start the server again.

**The page loads but has no styles or charts**
The static files are served by the app itself (`/static/...`). If you run behind a reverse proxy, forward
`/static/` too, and make sure the browser is not blocking the page's scripts.

## Uploading

Each file in the upload table has a status. The text next to it gives the reason.

| Status / message | Meaning and fix |
|---|---|
| **Skipped** — `already uploaded` | The same file (same content) is already loaded or in the queue. Nothing to do. To load it again, delete its data first (see [maintenance.md](maintenance.md#delete-data-by-hand)). After its raw data was removed by retention, the same file loads again without that. |
| **Failed** — `file exceeds 2048 MB` | Raise `PM_MAX_UPLOAD_MB`. |
| **Failed** — `unsafe or unreadable archive: uncompressed size exceeds limit` | The unpacked archive is larger than `PM_MAX_EXTRACT_MB`. Raise it if the archive is trusted. |
| **Failed** — `unsafe or unreadable archive: too many entries` | Raise `PM_MAX_ARCHIVE_ENTRIES`. |
| **Failed** — `unsafe or unreadable archive: not a zip archive` / `corrupt ...` | The file is not a complete zip. Download or copy it again. |
| **Failed** — `path traversal` / `absolute path` / `symlink in archive` | The archive is rejected for safety. Re-create it from the export folder. |
| **Failed** — `interrupted by restart; upload again` | The app was stopped while the file waited or loaded, and the file is gone. Upload it again. |
| **Failed** — `Unknown export format (top-level entries: …)` | Neither Export Tool 1 nor Export Tool 2 layout was found. Check that the zip holds the export (see [input-format.md](input-format.md)). |
| **Failed** — `Archive contains both ET1 and ET2 data; upload them separately` | Split the archive by tool. |
| **Failed** — `Archive does not look like Export Tool 1 …` / `… Export Tool 2 …` | The format chosen in the form (or `--format`) does not match the archive. Choose **Auto**. |
| **Partly loaded** — `interrupted after N points were loaded (…); upload the file again to complete it` | The import failed after part of the data was saved (e.g. disk full). The saved part is shown in charts. Fix the cause, then upload the same file again: it is not treated as a duplicate and completes the data without duplicates. |
| **Needs array** | The archive has no usable `export_metadata` (no serial number). Upload it again and pick the array in the **Array** field. |
| **Done** with warnings | Some members were skipped (unknown files, unreadable CSVs, skipped categories such as LU). The data that could be read is loaded. The warnings are listed at `http://127.0.0.1:8000/api/uploads/<upload ID>`. |

**Uploads are slow or stay "Queued"**
Files load one at a time; a day takes about 20 seconds (Export Tool 2) or 1.5–3 minutes (Export Tool 1, large
array) on a fast laptop, longer on a slower or busy machine, plus the upload itself. The **Time** column shows how
long each file took. While a large file loads, its charts fill in gradually. The queue resumes after
a restart if the files are still in `data/incoming/`.

**Upload fails behind a reverse proxy with "413 Request Entity Too Large"**
Raise the proxy's body size limit (e.g. nginx `client_max_body_size`) to at least `PM_MAX_UPLOAD_MB`.

## Charts

**A category or metric is missing**

- `LU` is not loaded by default (`PM_SKIP_CATEGORIES`).
- Metrics that only contain "no data" values (`-1`, `-3`), or files with a header only, create no series. An
  example is `Port/MFTarget` on arrays without mainframe ports.
- Cache/CLPR objects that are 0 in every metric over the whole history are hidden.
- Some metrics are hidden by default: click **Show all** under the metric list, or change the defaults with
  **Metrics…** or `config/metrics.yaml`.

**Old days are only drawn per hour, not per minute**
Raw data of uploads made more than `PM_RAW_RETENTION_DAYS` ago has been removed by the cleanup, so only hourly
data is left. The
panel shows the resolution used, e.g. `1 h + 1 min`. Increase the retention for the future; removed data comes
back by uploading the archives again.

**Gaps in a line**
A gap means no data for that time: the archive did not cover it, or the array reported "no data" (e.g. a
response time with no I/O in that minute). Daily Export Tool 1 exports start with a few hours of "no data", so a
chain of days shows a gap each morning.

**Times look shifted**
Times are stored exactly as in the export (array local time) without time zone conversion.

## Storage

**The DB file stays large after a cleanup or deletion**
Expected: the freed space is reused by later uploads. To shrink the file, stop the app and run
`uv run python -m app.cli compact` (see [maintenance.md](maintenance.md#db-size-and-compact)).

**Deleting an array returns "uploads of this array are still being processed"**
Wait until its uploads are finished, then delete again.

**Disk full during an upload**
The upload fails and its temporary files are removed. Free space (or delete old data and run `compact`), then
upload again.
