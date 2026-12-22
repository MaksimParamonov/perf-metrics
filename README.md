# Perf Metrics Viewer

A small local web app for storage-array performance data. Upload the performance export archives of a
Hitachi array (up to 24 hours each), and the app files the data by array and category
(MPU, Port, LDEV, Cache, ParityGroup, …). Both export tools are supported and detected automatically: Export
Tool 2 (newer arrays, e.g. VSP One B85) and Export Tool 1 (older arrays, e.g. the VSP 5000 series). You can then chart any metric for any period, across many days.

> Screenshot placeholder: array view with several chart panels (to be added as `docs/screenshot.png`).

- Several archives in one go (e.g. a whole week). Overlapping exports are merged, and loading the same file
  twice does not create duplicates.
- One history per array, recognized by its serial number from the archive; data of both export tools for the
  same array lands together.
- Each upload shows its status and processing time; the header shows the database size.
- Chart panels with synced zoom, two Y axes, stacked or total views, warning/alert lines, port link-speed
  lines, and PNG/JPG/PDF export.
- Tabs per array; the URL keeps the view, so a link opens the same charts.
- Two-tier storage: per-minute data for recent days, hourly averages/min/max for the long term. Data is
  cleaned up automatically, counted from its upload, so archives of past periods can be analyzed too.
- Runs on Windows, Linux and macOS. No internet access is needed at runtime (charts library included).

## Quick start (5 minutes)

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs Python 3.12 by itself
if it is missing.

```bash
git clone https://github.com/MaksimParamonov/perf-metrics.git perf-metrics
cd perf-metrics
uv sync
uv run uvicorn app.main:app
```

1. Open http://127.0.0.1:8000.
2. Click **Upload archive**, choose one or more export `.zip` files, and click **Upload**.
   Loading one day takes from about 20 seconds (Export Tool 2, mid-size array) to several minutes (Export Tool 1,
   large array), depending on the array size and the machine. Files load one at a time.
3. When the status turns to **Done**, open the array from the list, pick a metric in the tree on the left,
   and tick objects to chart them.

Stop the server with Ctrl+C. Data is kept in `data/metrics.duckdb`.

## Documentation

| Document | Contents |
|---|---|
| [docs/running.md](docs/running.md) | Install and run on Windows, Linux, macOS; ports, data folder, upgrades |
| [docs/configuration.md](docs/configuration.md) | Every `PM_*` setting with its default |
| [docs/input-format.md](docs/input-format.md) | Which archives are accepted, layout, limits, units |
| [docs/maintenance.md](docs/maintenance.md) | Automatic cleanup, manual deletion, backup and restore, DB size |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Common errors and fixes |
| [docs/components.md](docs/components.md) | Stack, why each part was chosen, architecture |

The HTTP API is described at http://127.0.0.1:8000/docs while the app is running.

## Development

```bash
uv sync                                       # includes dev tools
uv run pytest                                 # tests
uv run ruff check . && uv run ruff format --check .
```

Test data in `tests/fixtures/` is synthetic.

## License

[MIT](LICENSE). The bundled Apache ECharts (`app/web/static/echarts.min.js`) is under the Apache License 2.0.
