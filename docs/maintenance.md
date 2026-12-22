# Maintenance

## Automatic cleanup

Two retention settings control how long data stays after its upload (see [configuration.md](configuration.md#retention)):

| Tier | Setting | Default |
|---|---|---|
| Raw (per-minute) | `PM_RAW_RETENTION_DAYS` | 14 days |
| Hourly (avg/min/max) | `PM_HOURLY_RETENTION_DAYS` | 365 days |

`0` keeps a tier forever.

The cleanup runs at startup and then every `PM_CLEANUP_INTERVAL_HOURS` (default 24; `0` turns it off). Each run:

1. Removes the raw samples of uploads made before the raw cutoff, unless a newer upload covers the same time.
   Charts of those days are then drawn from hourly data, and the same file can be uploaded again to get the
   1-minute data back.
2. Removes raw and hourly data of uploads made before the hourly cutoff (again unless a newer upload covers it),
   and objects with no data left; those uploads are marked **Data deleted**.

Cutoffs are whole days back from today's midnight in the server's local time, and they apply to the **upload
time**, not to the dates in the data: an archive of a past period loaded today is kept like a fresh one. Cleanup
and uploads never run at the same time; one waits for the other.

Run the cleanup by hand:

- In the browser: array list → **Storage** card → **Run cleanup now**. The card also shows the settings, the
  current cutoffs, the DB size (used and free space), row counts and the last run.
- Command line (server stopped): `uv run python -m app.cli retention`.

## Delete data by hand

Every deletion is final; there is no undo. Back up first if in doubt (see below).

| What | Browser (array list) | Command line (server stopped) |
|---|---|---|
| One array with all its data, uploads and settings | **Delete** in the array's row, then click again to confirm | `uv run python -m app.cli delete-array <array ID> --yes` |
| All data before a date, all arrays or one | Storage card → date, array → **Delete**, click again | `uv run python -m app.cli purge --before 2026-01-01 [--array <ID>] --yes` |
| The data of one upload's period | (API only) `DELETE /api/uploads/<ID>` | `uv run python -m app.cli delete-upload <upload ID> --yes` |

- Array and upload IDs are listed by `uv run python -m app.cli stats`, and by `GET /api/arrays` and
  `GET /api/uploads` (see http://127.0.0.1:8000/docs).
- Without `--yes`, the commands refuse and delete nothing.
- An array cannot be deleted while one of its uploads is queued or loading. Wait until it finishes.
- Deleting an upload removes all of that array's data in the upload's time range, including the part that
  another overlapping upload also covered.
- After a deletion, the same archives can be uploaded again.

### Reset everything

To start with an empty database:

1. Stop the app.
2. Delete `data/metrics.duckdb` and `data/metrics.duckdb.wal` (if present), or the files set by `PM_DB_PATH`.
3. Start the app. A new empty database is created. Settings changed in the UI (visible metrics, thresholds,
   port speeds) are lost too; the YAML defaults apply again.

## DB size and compact

Measured on one VSP One B85 array with 1-minute sampling and LU skipped:

| Data | Size |
|---|---|
| Raw, per day | about 60 MB |
| Hourly, per day | about 5 MB |
| One array at the defaults (14 days raw + 365 days hourly) | about 0.85 + 1.9 ≈ **2.7 GB** |

Smaller arrays (fewer ports, LDEVs, MPUs) need proportionally less. An Export Tool 1 day of a large array (default
skip list) takes about 0.4 GB raw, so 14 days are about 5.5 GB.

The header of every page shows the current DB file size; the array list shows an estimate per array.

The DB file **does not shrink** after cleanup or deletion. The freed space is reused by later uploads, so the
size levels off. To give space back to the disk after a large deletion:

```bash
# stop the app first
uv run python -m app.cli compact                 # e.g. "metrics.duckdb: 66.0 MB -> 6.5 MB"
uv run python -m app.cli compact --keep-backup   # also keep the old file as metrics.duckdb.bak
```

`compact` copies the database into a new file, checks the row counts of every table, and only then replaces
the old file. It needs free disk space for the copy.

## Backup and restore

The whole state is one file, `data/metrics.duckdb` (or `PM_DB_PATH`).

Backup:

1. Stop the app (or at least make sure no upload is running), so the file is consistent.
2. Copy `metrics.duckdb`, and `metrics.duckdb.wal` if it exists, to the backup location.
3. Start the app.

Restore:

1. Stop the app.
2. Replace `metrics.duckdb` with the backup copy. Delete any `metrics.duckdb.wal` that does not belong to
   the backup.
3. Start the app.

The archives themselves are not kept by the app after loading. Keeping the original export files is the
simplest second backup: any period can be rebuilt by uploading them again.
