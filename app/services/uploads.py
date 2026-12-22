"""Upload queue: store incoming files, dedupe by SHA-256, process sequentially in one worker."""

import hashlib
import logging
import queue
import shutil
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from app.config import Settings, parse_categories
from app.db.connection import Database
from app.ingest.archive import ArchiveError, Limits
from app.ingest.detect import AUTO, FormatError
from app.ingest.loader import IngestOptions, NeedsArray, PartialIngest, ingest_archive
from app.services import retention

log = logging.getLogger(__name__)

CHUNK = 1024 * 1024
ACTIVE = ("queued", "processing")


class UploadTooLarge(Exception):
    pass


@dataclass(frozen=True)
class Job:
    upload_id: int
    path: Path
    array_id: int | None
    fmt: str = AUTO  # requested format: auto | et1 | et2
    include: frozenset[str] = frozenset()  # categories imported although skipped by settings


class UploadService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.incoming = settings.incoming_dir
        self.incoming.mkdir(parents=True, exist_ok=True)
        self._queue: queue.Queue[Job | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    # ---- lifecycle -------------------------------------------------------------------------

    def start(self) -> None:
        self._recover()
        self._thread = threading.Thread(target=self._run, name="ingest-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread:
            self._queue.put(None)
            self._thread.join(timeout=30)
            self._thread = None

    def wait_idle(self) -> None:
        """Block until every queued job has been processed (tests, CLI)."""
        self._queue.join()

    def _recover(self) -> None:
        """Re-queue uploads left queued/processing by a previous run if the file is still here."""
        with self.db.read() as cur:
            rows = cur.execute(
                "SELECT id, sha256, array_id, coalesce(source, 'auto'), include_categories "
                "FROM uploads WHERE status IN ('queued', 'processing') ORDER BY id"
            ).fetchall()
        for upload_id, sha, array_id, fmt, include in rows:
            path = self.incoming / f"{upload_id}-{sha}.zip"
            if path.exists():
                self._set(upload_id, status="queued")
                self._queue.put(Job(upload_id, path, array_id, fmt, parse_categories(include)))
            else:
                self._finish(upload_id, "failed", error="interrupted by restart; upload again")

    # ---- submit ----------------------------------------------------------------------------

    def submit(
        self,
        files: list[tuple[str, BinaryIO]],
        array_id: int | None = None,
        fmt: str = AUTO,
        include: frozenset[str] = frozenset(),
    ) -> dict:
        """Store files, create a batch, enqueue non-duplicates. Returns the batch summary.
        `fmt` (auto | et1 | et2) is kept in `uploads.source` until the file is processed;
        `include` (categories to import although the settings skip them) in
        `uploads.include_categories`."""
        with self.db.transaction(exclusive=False) as cur:
            batch_id = cur.execute(
                "INSERT INTO batches (files_total) VALUES (?) RETURNING id", [len(files)]
            ).fetchone()[0]
        seen: set[str] = set()
        out = []
        for filename, stream in files:
            job = Job(0, Path(), array_id, fmt, frozenset(include))
            out.append(self._submit_one(batch_id, filename, stream, job, seen))
        return {"batch_id": batch_id, "uploads": out}

    def _submit_one(
        self,
        batch_id: int,
        filename: str,
        stream: BinaryIO,
        spec: Job,
        seen: set[str],
    ) -> dict:
        """`spec` carries the upload options (array, format, include); id and path are set here."""
        array_id = spec.array_id
        tmp = self.incoming / f"tmp-{uuid.uuid4().hex}"
        try:
            sha, size = self._store(stream, tmp)
        except UploadTooLarge as exc:
            tmp.unlink(missing_ok=True)
            uid = self._insert(batch_id, filename, "", 0, "failed", array_id, error=str(exc))
            return {"upload_id": uid, "filename": filename, "status": "failed", "error": str(exc)}

        duplicate = sha in seen or self._known(sha)
        seen.add(sha)
        if duplicate:
            tmp.unlink(missing_ok=True)
            msg = "already uploaded"
            uid = self._insert(batch_id, filename, sha, size, "skipped", array_id, error=msg)
            return {"upload_id": uid, "filename": filename, "status": "skipped", "error": msg}

        uid = self._insert(
            batch_id, filename, sha, size, "queued", array_id, fmt=spec.fmt, include=spec.include
        )
        path = self.incoming / f"{uid}-{sha}.zip"
        tmp.replace(path)
        self._queue.put(Job(uid, path, array_id, spec.fmt, spec.include))
        return {"upload_id": uid, "filename": filename, "status": "queued", "error": None}

    def _store(self, stream: BinaryIO, dest: Path) -> tuple[str, int]:
        limit = self.settings.max_upload_mb * 1024 * 1024
        digest = hashlib.sha256()
        size = 0
        with dest.open("wb") as out:
            while chunk := stream.read(CHUNK):
                size += len(chunk)
                if size > limit:
                    raise UploadTooLarge(f"file exceeds {self.settings.max_upload_mb} MB")
                digest.update(chunk)
                out.write(chunk)
        return digest.hexdigest(), size

    def _known(self, sha: str) -> bool:
        """Already loaded with its raw data still kept (or waiting): a duplicate. A file whose
        raw data retention removed can be loaded again to get the 1-minute data back."""
        raw_cut = retention.cutoffs(self.settings)["raw"]
        with self.db.read() as cur:
            return bool(
                cur.execute(
                    "SELECT count(*) FROM uploads WHERE sha256 = ? AND ("
                    "status IN ('queued', 'processing') OR (status = 'done' AND "
                    f"(CAST(? AS TIMESTAMP) IS NULL OR {retention.LOADED_AT} >= ?)))",
                    [sha, raw_cut, raw_cut],
                ).fetchone()[0]
            )

    def _insert(
        self,
        batch_id: int,
        filename: str,
        sha: str,
        size: int,
        status: str,
        array_id: int | None,
        error: str | None = None,
        fmt: str = AUTO,
        include: frozenset[str] = frozenset(),
    ) -> int:
        finished = None if status in ACTIVE else datetime.now()
        source = None if fmt == AUTO else fmt
        inc = ",".join(sorted(include)) or None
        with self.db.transaction(exclusive=False) as cur:
            return cur.execute(
                "INSERT INTO uploads (batch_id, array_id, filename, sha256, size_bytes, source, "
                "include_categories, status, error, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                [batch_id, array_id, filename, sha, size, source, inc, status, error, finished],
            ).fetchone()[0]

    # ---- worker ----------------------------------------------------------------------------

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            try:
                if job is None:
                    return
                self._process(job)
            except Exception:  # never let the worker die
                log.exception("worker error")
            finally:
                self._queue.task_done()

    def _process(self, job: Job) -> None:
        s = self.settings
        with self.db.transaction(exclusive=False) as cur:
            cur.execute(
                "UPDATE uploads SET status = 'processing', started_at = ? WHERE id = ?",
                [datetime.now(), job.upload_id],
            )
        work = s.data_dir / "work" / str(job.upload_id)
        opts = IngestOptions(
            limits=Limits(
                max_total_bytes=s.max_extract_mb * 1024 * 1024, max_entries=s.max_archive_entries
            ),
            skip_categories=s.skipped_categories,
            et1_skip_categories=s.et1_skipped_categories,
            include_categories=job.include,
            array_id=job.array_id,
            format=job.fmt,
        )
        try:
            res = ingest_archive(self.db, job.path, work, opts)
        except NeedsArray as exc:
            self._finish(job.upload_id, "needs_array", error=str(exc))
        except ArchiveError as exc:
            self._finish(job.upload_id, "failed", error=f"unsafe or unreadable archive: {exc}")
        except FormatError as exc:
            self._finish(job.upload_id, "failed", error=str(exc))
        except PartialIngest as exc:
            # The committed part stays (with rollups): show what was loaded; the same file is
            # not a duplicate (only 'done' is), so loading it again completes it.
            log.error("ingest of upload %s interrupted: %s", job.upload_id, exc.cause)
            r = exc.result
            with self.db.transaction(exclusive=False) as cur:
                cur.execute(
                    "UPDATE uploads SET status = 'partial', array_id = ?, source = ?, "
                    "period_from = ?, period_to = ?, points = ?, error = ?, finished_at = ? "
                    "WHERE id = ?",
                    [r.array_id, r.source, r.period_from, r.period_to, r.points, str(exc),
                     datetime.now(), job.upload_id],
                )  # fmt: skip
        except Exception as exc:
            log.exception("ingest failed for upload %s", job.upload_id)
            self._finish(job.upload_id, "failed", error=f"{type(exc).__name__}: {exc}")
        else:
            with self.db.transaction(exclusive=False) as cur:
                cur.execute(
                    "UPDATE uploads SET status = 'done', array_id = ?, source = ?, "
                    "period_from = ?, period_to = ?, interval_sec = ?, points = ?, error = NULL, "
                    "finished_at = ? WHERE id = ?",
                    [
                        res.array_id,
                        res.source,
                        res.period_from,
                        res.period_to,
                        res.interval_sec,
                        res.points,
                        datetime.now(),
                        job.upload_id,
                    ],
                )
                if res.warnings:
                    cur.executemany(
                        "INSERT INTO upload_warnings (upload_id, path, message) VALUES (?, ?, ?)",
                        [(job.upload_id, p, m) for p, m in res.warnings],
                    )
        finally:
            job.path.unlink(missing_ok=True)
            shutil.rmtree(work, ignore_errors=True)

    def _set(self, upload_id: int, status: str) -> None:
        with self.db.transaction(exclusive=False) as cur:
            cur.execute("UPDATE uploads SET status = ? WHERE id = ?", [status, upload_id])

    def _finish(self, upload_id: int, status: str, error: str) -> None:
        with self.db.transaction(exclusive=False) as cur:
            cur.execute(
                "UPDATE uploads SET status = ?, error = ?, finished_at = ? WHERE id = ?",
                [status, error, datetime.now(), upload_id],
            )


# ---- read models ---------------------------------------------------------------------------

UPLOAD_COLUMNS = (
    "id, batch_id, array_id, filename, sha256, size_bytes, source, include_categories, "
    "period_from, period_to, "
    "interval_sec, status, points, error, created_at, started_at, finished_at"
)


def _row_to_upload(cols: list[str], row: tuple) -> dict:
    d = dict(zip(cols, row, strict=True))
    d["upload_id"] = d.pop("id")
    d["duration_sec"] = duration_sec(d["started_at"], d["finished_at"])
    return d


def duration_sec(started: datetime | None, finished: datetime | None) -> float | None:
    """Processing time of a finished upload; None while queued or processing, or for rows
    from before schema v7 (no start time) and uploads never processed (duplicates)."""
    if started is None or finished is None:
        return None
    return round((finished - started).total_seconds(), 1)


def list_uploads(db: Database, array_id: int | None = None, batch_id: int | None = None) -> list:
    where, params = [], []
    if array_id is not None:
        where.append("array_id = ?")
        params.append(array_id)
    if batch_id is not None:
        where.append("batch_id = ?")
        params.append(batch_id)
    sql = f"SELECT {UPLOAD_COLUMNS} FROM uploads"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC" if batch_id is None else " ORDER BY id"
    with db.read() as cur:
        res = cur.execute(sql, params)
        cols = [c[0] for c in res.description]
        return [_row_to_upload(cols, r) for r in res.fetchall()]


def get_upload(db: Database, upload_id: int) -> dict | None:
    with db.read() as cur:
        res = cur.execute(f"SELECT {UPLOAD_COLUMNS} FROM uploads WHERE id = ?", [upload_id])
        cols = [c[0] for c in res.description]
        row = res.fetchone()
        if not row:
            return None
        out = _row_to_upload(cols, row)
        out["warnings"] = [
            {"path": p, "message": m}
            for p, m in cur.execute(
                "SELECT path, message FROM upload_warnings WHERE upload_id = ?", [upload_id]
            ).fetchall()
        ]
    return out


def get_batch(db: Database, batch_id: int) -> dict | None:
    with db.read() as cur:
        row = cur.execute("SELECT files_total FROM batches WHERE id = ?", [batch_id]).fetchone()
    if not row:
        return None
    uploads = list_uploads(db, batch_id=batch_id)
    counts: dict[str, int] = {}
    for u in uploads:
        counts[u["status"]] = counts.get(u["status"], 0) + 1
    finished = sum(n for st, n in counts.items() if st not in ACTIVE)
    return {
        "batch_id": batch_id,
        "files_total": row[0],
        "finished": finished,
        "complete": finished == row[0],
        "counts": counts,
        "uploads": uploads,
    }
