"""One DuckDB connection per process. Writers serialize on a lock; readers use cursors."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

import duckdb

from app.db.migrations import migrate
from app.ingest.units import sync_catalog


class Database:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = duckdb.connect(str(path))
        self.write_lock = threading.Lock()
        migrate(self._conn)
        # Units are derived from rules in code; re-apply them so a rule change needs no re-import.
        sync_catalog(self._conn)

    def cursor(self) -> duckdb.DuckDBPyConnection:
        """A new cursor on the shared connection; safe to use from one thread."""
        return self._conn.cursor()

    @contextmanager
    def read(self) -> Iterator[duckdb.DuckDBPyConnection]:
        cur = self.cursor()
        try:
            yield cur
        finally:
            cur.close()

    @contextmanager
    def transaction(self, exclusive: bool = True) -> Iterator[duckdb.DuckDBPyConnection]:
        """Write transaction. `exclusive` (default) serializes on the process write lock:
        used for ingest and bulk deletes. Small bookkeeping writes (uploads, batches) pass
        exclusive=False so they are not blocked by a long ingest; DuckDB's MVCC keeps them
        consistent. Temp tables created on the yielded cursor live until the block ends."""
        lock = self.write_lock if exclusive else nullcontext()
        with lock:
            cur = self.cursor()
            cur.execute("BEGIN TRANSACTION")
            try:
                yield cur
                cur.execute("COMMIT")
            except BaseException:
                cur.execute("ROLLBACK")
                raise
            finally:
                cur.close()

    def close(self) -> None:
        self._conn.close()
