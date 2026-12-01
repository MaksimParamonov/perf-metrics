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

from app.config import Settings
from app.db.connection import Database
from app.ingest.archive import ArchiveError, Limits
from app.ingest.loader import IngestOptions, NeedsArray, ingest_archive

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
                "SELECT id, sha256, array_id FROM uploads WHERE status IN ('queued', 'processing') "
                "ORDER BY id"
            ).fetchall()
        for upload_id, sha, array_id in rows:
            path = self.incoming / f"{upload_id}-{sha}.zip"
            if path.exists():
                self._set(upload_id, status="queued")
                self._queue.put(Job(upload_id, path, array_id))
            else:
                self._finish(upload_id, "failed", error="interrupted by restart; upload again")

    # ---- submit ----------------------------------------------------------------------------

    def submit(self, files: list[tuple[str, BinaryIO]], array_id: int | None = None) -> dict:
        """Store files, create a batch, enqueue non-duplicates. Returns the batch summary."""
        with self.db.transaction(exclusive=False) as cur:
            batch_id = cur.execute(
                "INSERT INTO batches (files_total) VALUES (?) RETURNING id", [len(files)]
            ).fetchone()[0]
        seen: set[str] = set()
        out = []
        for filename, stream in files:
            out.append(self._submit_one(batch_id, filename, stream, array_id, seen))
        return {"batch_id": batch_id, "uploads": out}

    def _submit_one(
        self,
        batch_id: int,
        filename: str,
        stream: BinaryIO,
        array_id: int | None,
        seen: set[str],
    ) -> dict:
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

        uid = self._insert(batch_id, filename, sha, size, "queued", array_id)
        path = self.incoming / f"{uid}-{sha}.zip"
        tmp.replace(path)
        self._queue.put(Job(uid, path, array_id))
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
        with self.db.read() as cur:
            return bool(
                cur.execute(
                    "SELECT count(*) FROM uploads WHERE sha256 = ? "
                    "AND status IN ('done', 'queued', 'processing')",
                    [sha],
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
    ) -> int:
        finished = None if status in ACTIVE else datetime.now()
        with self.db.transaction(exclusive=False) as cur:
            return cur.execute(
                "INSERT INTO uploads (batch_id, array_id, filename, sha256, size_bytes, status, "
                "error, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                [batch_id, array_id, filename, sha, size, status, error, finished],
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
        self._set(job.upload_id, status="processing")
        work = s.data_dir / "work" / str(job.upload_id)
        opts = IngestOptions(
            limits=Limits(
                max_total_bytes=s.max_extract_mb * 1024 * 1024, max_entries=s.max_archive_entries
            ),
            skip_categories=s.skipped_categories,
            array_id=job.array_id,
        )
        try:
            res = ingest_archive(self.db, job.path, work, opts)
        except NeedsArray as exc:
            self._finish(job.upload_id, "needs_array", error=str(exc))
        except ArchiveError as exc:
            self._finish(job.upload_id, "failed", error=f"unsafe or unreadable archive: {exc}")
        except Exception as exc:
            log.exception("ingest failed for upload %s", job.upload_id)
            self._finish(job.upload_id, "failed", error=f"{type(exc).__name__}: {exc}")
        else:
            with self.db.transaction(exclusive=False) as cur:
                cur.execute(
                    "UPDATE uploads SET status = 'done', array_id = ?, period_from = ?, "
                    "period_to = ?, interval_sec = ?, points = ?, error = NULL, finished_at = ? "
                    "WHERE id = ?",
                    [
                        res.array_id,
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
    "id, batch_id, array_id, filename, sha256, size_bytes, period_from, period_to, "
    "interval_sec, status, points, error, created_at, finished_at"
)


def _row_to_upload(cols: list[str], row: tuple) -> dict:
    d = dict(zip(cols, row, strict=True))
    d["upload_id"] = d.pop("id")
    return d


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
