# Running

## Requirements

- Windows 10/11, Linux, or macOS.
- [uv](https://docs.astral.sh/uv/getting-started/installation/). uv downloads Python 3.12 if it is missing.
- Disk: plan about 3 GB per array at the default retention (see [maintenance.md](maintenance.md)).
- Memory: 4 GB free is comfortable for loading one day of a large array.

Install uv:

```bash
# Linux, macOS
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Or with pip: `pip install uv`.

## Install

```bash
git clone https://github.com/MaksimParamonov/perf-metrics.git perf-metrics
cd perf-metrics
uv sync --no-dev
```

`uv sync` creates `.venv/` in the project folder with the exact versions from `uv.lock`. Drop `--no-dev` if
you want to run the tests.

## Start

Run from the project folder (the data folder and `.env` are found relative to it):

```bash
uv run uvicorn app.main:app
```

Open http://127.0.0.1:8000. Stop with Ctrl+C.

The commands are the same on Windows (PowerShell or cmd), Linux and macOS.

### Address and port

By default the app listens on `127.0.0.1:8000`, reachable only from the same machine. To change it:

```bash
uv run uvicorn app.main:app --port 8080                  # another port
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000   # reachable from other machines
```

The app has **no login**. Anyone who can reach the port can upload and delete data. Open it to the network
only where that is acceptable, or put it behind a reverse proxy with authentication.

Run a **single process**: do not use `--workers` greater than 1. The DuckDB file has one writer.

### Data folder

Everything the app stores is in `data/` (or `PM_DATA_DIR`):

- `metrics.duckdb` (+ a temporary `metrics.duckdb.wal`): the database.
- `incoming/`: uploaded files waiting to be loaded; each is removed once loaded.
- `work/`: temporary unpacked archives while a file is loading; emptied afterwards.

To keep data elsewhere, set `PM_DATA_DIR` (see [configuration.md](configuration.md)).

### Run in the background

- **Linux** (systemd), `/etc/systemd/system/perf-metrics.service`:

  ```ini
  [Unit]
  Description=Perf Metrics Viewer
  After=network.target

  [Service]
  User=perf
  WorkingDirectory=/opt/perf-metrics
  ExecStart=/usr/local/bin/uv run --no-dev uvicorn app.main:app --host 127.0.0.1 --port 8000
  Restart=on-failure

  [Install]
  WantedBy=multi-user.target
  ```

  Then `sudo systemctl enable --now perf-metrics`. Adjust the user and paths (`which uv` shows the uv path).

- **Windows**: start it from a terminal, or create a Task Scheduler task "At log on" running
  `uv run uvicorn app.main:app` with the project folder as "Start in".

## Command line

The same functions without the browser. **Stop the server first**: the CLI opens the DB file directly.

```bash
uv run python -m app.cli import path/to/archives/      # a folder of .zip files, or one or more files
uv run python -m app.cli stats                         # arrays, upload IDs, row counts, DB size
uv run python -m app.cli profile archive.zip --category Port   # per-metric statistics, nothing is loaded
uv run python -m app.cli retention                     # apply the retention settings now
uv run python -m app.cli delete-array 1 --yes
uv run python -m app.cli delete-upload 7 --yes
uv run python -m app.cli purge --before 2026-01-01 [--array 1] --yes
uv run python -m app.cli compact                       # shrink the DB file
```

`uv run python -m app.cli --help` and `<command> --help` list all options. Deletion is described in
[maintenance.md](maintenance.md).

## Upgrade

1. Stop the app.
2. Back up the DB file (see [maintenance.md](maintenance.md#backup-and-restore)).
3. Get the new version and update the dependencies:

   ```bash
   git pull
   uv sync --no-dev
   ```

4. Start the app. Schema changes are applied automatically at startup. Going back to an older version is not supported; restore
   the backup instead, so keep it until you are sure.

## Move to another machine

Copy the project folder (or clone it again) and the data folder with the DB file, run `uv sync --no-dev`,
and start. The DB file works across operating systems.

## Docker and Kubernetes

A container image and Kubernetes/OpenShift manifests are planned for a later release. Until then, run the
app with uv as above.

If you build your own container: run one replica only (one writer per DB file), store `PM_DATA_DIR` on a
persistent volume, start with `--host 0.0.0.0`, and use `/health` for liveness and readiness probes.
