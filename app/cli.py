"""Command line: `uv run python -m app.cli <command>`.

  import <file|folder> [...]  load archives without the browser (same queue and dedup as uploads)
  stats                       arrays, uploads, row counts, DB size
  retention                   apply PM_RAW_RETENTION_DAYS / PM_HOURLY_RETENTION_DAYS now
                              (counted from when each upload was loaded)
  delete-array ID --yes       delete an array with all its data
  delete-upload ID --yes      delete the data of one upload's period
  purge --before DATE [--array ID] --yes
                              delete all data older than DATE (YYYY-MM-DD)
  compact [--keep-backup]     rewrite the DB file to give space freed by deletes back to the disk
  profile <archive> [--category C [--subcategory S]] [--json]
                              per-metric stats of an archive, nothing is loaded

The CLI opens the DuckDB file directly, so stop the web server first (one writer per file).
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import duckdb

from app.config import get_settings, parse_categories
from app.db.compact import CompactError, compact
from app.db.connection import Database
from app.ingest.archive import ArchiveError, Limits
from app.ingest.detect import AUTO, FORMATS
from app.ingest.profile import format_table, profile_archive
from app.services import deletion
from app.services.retention import run_cleanup
from app.services.uploads import UploadService, get_batch


def _collect(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            files.extend(
                sorted(
                    f for f in p.iterdir() if f.is_file() and f.suffix.lower() in (".zip", ".csv")
                )
            )
        elif p.is_file():
            files.append(p)
        else:
            print(f"Not found: {p}", file=sys.stderr)
    return files


def _open_db() -> Database:
    settings = get_settings()
    try:
        return Database(settings.db_file, settings.duckdb_memory_limit or None)
    except duckdb.IOException as exc:
        sys.exit(
            f"Cannot open {settings.db_file}: {exc}\nIs the web server running? Stop it first."
        )


def _duration(sec: float) -> str:
    """Processing time as "45 s", "2 min 05 s", "1 h 03 min"."""
    s = round(sec)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s"
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


def cmd_import(args: argparse.Namespace) -> int:
    files = _collect(args.paths)
    if not files:
        print("No archives to import.", file=sys.stderr)
        return 1
    db = _open_db()
    service = UploadService(db, get_settings())
    service.start()
    try:
        handles = [f.open("rb") for f in files]
        try:
            batch = service.submit(
                [(f.name, h) for f, h in zip(files, handles, strict=True)],
                fmt=args.format,
                include=parse_categories(",".join(args.include)),
            )
        finally:
            for h in handles:
                h.close()
        print(f"Batch {batch['batch_id']}: {len(files)} file(s) queued, processing…")
        service.wait_idle()
        summary = get_batch(db, batch["batch_id"])
    finally:
        service.stop()
        db.close()
    failed = 0
    for u in summary["uploads"]:
        line = f"  {u['status']:<11} {u['filename']}"
        if u["duration_sec"] is not None:
            line += f"  {_duration(u['duration_sec'])}"
        if u["points"]:
            line += f"  {u['points']:,} points  {u['period_from']} – {u['period_to']}"
        if u["error"]:
            line += f"  ({u['error']})"
        print(line)
        failed += u["status"] in ("failed", "partial", "needs_array")
    print("Counts: " + ", ".join(f"{k} {v}" for k, v in summary["counts"].items()))
    return 1 if failed else 0


def cmd_stats(_: argparse.Namespace) -> int:
    db = _open_db()
    try:
        with db.read() as cur:
            arrays = cur.execute(
                "SELECT a.id, a.serial, a.model, count(s.id) FROM arrays a "
                "LEFT JOIN series s ON s.array_id = a.id GROUP BY ALL ORDER BY a.id"
            ).fetchall()
            rows = cur.execute("SELECT count(*), min(ts), max(ts) FROM metrics").fetchone()
            hourly = cur.execute(
                "SELECT count(*), min(hour), max(hour) FROM metrics_hourly"
            ).fetchone()
            uploads = cur.execute(
                "SELECT status, count(*) FROM uploads GROUP BY status ORDER BY status"
            ).fetchall()
            loaded = cur.execute(
                "SELECT id, array_id, filename, period_from, period_to FROM uploads "
                "WHERE status IN ('done', 'partial') ORDER BY array_id, period_from"
            ).fetchall()
    finally:
        db.close()
    path = get_settings().db_file
    size = path.stat().st_size / 2**20 if path.exists() else 0
    print(f"DB: {path} ({size:,.1f} MB)")
    for aid, serial, model, series in arrays:
        print(f"  array {aid}: {model or '?'} {serial}, {series:,} series")
        for uid, _, name, lo, hi in (u for u in loaded if u[1] == aid):
            period = f"{lo:%Y-%m-%d %H:%M} – {hi:%Y-%m-%d %H:%M}" if lo else "no data"
            print(f"    upload {uid}: {name}  {period}")
    print(f"Raw rows: {rows[0]:,}  ({rows[1]} – {rows[2]})")
    print(f"Hourly rows: {hourly[0]:,}  ({hourly[1]} – {hourly[2]})")
    print("Uploads: " + (", ".join(f"{s} {n}" for s, n in uploads) or "none"))
    return 0


def cmd_retention(_: argparse.Namespace) -> int:
    settings = get_settings()
    db = _open_db()
    try:
        res = run_cleanup(db, settings)
    finally:
        db.close()
    for tier, cut in res["cutoffs"].items():
        print(
            f"{tier:<7} expired for uploads loaded before {cut:%Y-%m-%d %H:%M}"
            if cut
            else f"{tier:<7} kept forever"
        )
    print(
        f"Removed: {res['raw_rows']:,} raw rows, {res['hourly_rows']:,} hourly rows, "
        f"{res['series']:,} series, {res['uploads']} upload(s) marked deleted"
    )
    return 0


def _removed(res: dict) -> str:
    parts = [f"{res[k]:,} {k.replace('_', ' ')}" for k in ("raw_rows", "hourly_rows", "series")]
    if "uploads" in res:
        parts.append(f"{res['uploads']:,} uploads")
    return "Removed: " + ", ".join(parts)


def _delete(args: argparse.Namespace, what: str, action) -> int:
    if not args.yes:
        print(f"This deletes {what} and cannot be undone. Add --yes to confirm.", file=sys.stderr)
        return 2
    db = _open_db()
    try:
        print(_removed(action(db)))
    except (deletion.NotFound, deletion.Conflict) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        db.close()
    return 0


def cmd_delete_array(args: argparse.Namespace) -> int:
    return _delete(
        args, f"array {args.id} with all its data",
        lambda db: deletion.delete_array(db, args.id),
    )  # fmt: skip


def cmd_delete_upload(args: argparse.Namespace) -> int:
    return _delete(
        args, f"the data of upload {args.id}'s period",
        lambda db: deletion.delete_upload(db, args.id),
    )  # fmt: skip


def cmd_purge(args: argparse.Namespace) -> int:
    scope = f"array {args.array}" if args.array is not None else "all arrays"
    return _delete(
        args, f"all data of {scope} before {args.before:%Y-%m-%d}",
        lambda db: deletion.delete_before(db, args.before, args.array),
    )  # fmt: skip


def cmd_compact(args: argparse.Namespace) -> int:
    path = get_settings().db_file
    try:
        before, after = compact(path, args.keep_backup)
    except duckdb.IOException as exc:
        sys.exit(f"Cannot open {path}: {exc}\nIs the web server running? Stop it first.")
    except CompactError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{path}: {before / 2**20:,.1f} MB -> {after / 2**20:,.1f} MB")
    if args.keep_backup:
        print(f"Previous file kept as {path.name}.bak")
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    settings = get_settings()
    path = Path(args.archive)
    if not path.is_file():
        print(f"Not found: {path}", file=sys.stderr)
        return 1
    limits = Limits(settings.max_extract_mb * 1024 * 1024, settings.max_archive_entries)
    try:
        profiles = profile_archive(
            path, limits, args.category, args.subcategory, settings.skipped_categories
        )
    except ArchiveError as exc:
        print(f"Cannot read {path}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps([p.as_dict() for p in profiles], indent=1, default=str))
    else:
        print(format_table(profiles))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="Import archive files or folders of .zip archives")
    imp.add_argument("paths", nargs="+")
    imp.add_argument(
        "--format",
        choices=FORMATS,
        default=AUTO,
        help="Export tool that wrote the files: auto (default), et1 or et2",
    )
    imp.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="CATEGORY",
        help="Import a category the settings skip, for these files only (e.g. --include LU)",
    )
    imp.set_defaults(func=cmd_import)
    st = sub.add_parser("stats", help="Show arrays, uploads and row counts")
    st.set_defaults(func=cmd_stats)
    rt = sub.add_parser("retention", help="Apply retention now (counted from upload time)")
    rt.set_defaults(func=cmd_retention)
    da = sub.add_parser("delete-array", help="Delete an array with all its data")
    da.add_argument("id", type=int, help="Array ID (see `stats`)")
    da.add_argument("--yes", action="store_true", help="Confirm the deletion")
    da.set_defaults(func=cmd_delete_array)
    du = sub.add_parser("delete-upload", help="Delete the data of one upload's period")
    du.add_argument("id", type=int, help="Upload ID (GET /api/uploads)")
    du.add_argument("--yes", action="store_true", help="Confirm the deletion")
    du.set_defaults(func=cmd_delete_upload)
    pg = sub.add_parser("purge", help="Delete all data older than a date")
    pg.add_argument("--before", required=True, type=datetime.fromisoformat, help="YYYY-MM-DD")
    pg.add_argument("--array", type=int, help="Only this array ID (default: all arrays)")
    pg.add_argument("--yes", action="store_true", help="Confirm the deletion")
    pg.set_defaults(func=cmd_purge)
    cp = sub.add_parser("compact", help="Shrink the DB file after large deletions")
    cp.add_argument("--keep-backup", action="store_true", help="Keep the old file as .bak")
    cp.set_defaults(func=cmd_compact)
    pr = sub.add_parser("profile", help="Per-metric stats of an archive (read-only)")
    pr.add_argument("archive")
    pr.add_argument("--category", help="Only this category (also one skipped by default, e.g. LU)")
    pr.add_argument("--subcategory")
    pr.add_argument("--json", action="store_true", help="Machine-readable output")
    pr.set_defaults(func=cmd_profile)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
