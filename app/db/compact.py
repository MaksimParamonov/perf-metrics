"""Rewrite the DB into a new file. DuckDB reuses blocks freed by deletes but never shrinks the
file; after a large cleanup or deletion, `cli compact` gives the space back to the disk.

The server must be stopped (one process per file). The copy is checked (row count per table)
before it replaces the original; the original is kept as `<name>.bak` until the swap succeeds.
"""

from pathlib import Path

import duckdb


class CompactError(RuntimeError):
    pass


def _counts(conn: duckdb.DuckDBPyConnection, catalog: str) -> dict[str, int]:
    tables = conn.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog = ? AND table_type = 'BASE TABLE' ORDER BY table_name",
        [catalog],
    ).fetchall()
    return {
        t: conn.execute(f'SELECT count(*) FROM "{catalog}"."{t}"').fetchone()[0] for (t,) in tables
    }


def compact(path: Path, keep_backup: bool = False) -> tuple[int, int]:
    """Returns (size before, size after) in bytes."""
    if not path.exists():
        raise CompactError(f"{path} does not exist")
    tmp = path.with_name(path.name + ".compact")
    bak = path.with_name(path.name + ".bak")
    tmp.unlink(missing_ok=True)
    conn = duckdb.connect(str(path))
    try:
        conn.execute("CHECKPOINT")
        before = path.stat().st_size
        src = conn.execute("SELECT current_database()").fetchone()[0]
        conn.execute("ATTACH ? AS compacted", [str(tmp)])
        conn.execute(f'COPY FROM DATABASE "{src}" TO compacted')
        if _counts(conn, src) != _counts(conn, "compacted"):
            raise CompactError("row counts of the copy differ; original left unchanged")
        conn.execute("DETACH compacted")
    except Exception:
        conn.close()
        tmp.unlink(missing_ok=True)
        raise
    conn.close()
    bak.unlink(missing_ok=True)
    path.replace(bak)
    tmp.replace(path)
    if not keep_backup:
        bak.unlink()
    return before, path.stat().st_size
