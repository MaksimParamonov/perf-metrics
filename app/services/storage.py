"""Database size: the file, DuckDB's used/free blocks and an estimate per array.

DuckDB cannot report bytes per array (columns of all arrays share row groups), so the size of
an array is estimated from its share of rows: the used blocks (+ WAL) split by raw rows +
HOURLY_WEIGHT × hourly rows (an hourly row holds sum, count, min and max: about twice a raw
row's bytes).
"""

from pathlib import Path

from app.db.connection import Database

HOURLY_WEIGHT = 2


def file_bytes(path: Path) -> tuple[int, int]:
    """(DB file, WAL file) sizes in bytes; 0 when absent (e.g. an in-memory DB)."""
    wal = path.with_name(path.name + ".wal")
    return (
        path.stat().st_size if path.is_file() else 0,
        wal.stat().st_size if wal.is_file() else 0,
    )


def storage_info(db: Database, path: Path) -> dict:
    """File, WAL, used and free bytes, the memory limit, row counts and size per array."""
    db_file, wal = file_bytes(path)
    with db.read() as cur:
        (block, total, used, free, mem_limit) = cur.execute(
            "SELECT block_size, total_blocks, used_blocks, free_blocks, memory_limit "
            "FROM pragma_database_size() WHERE database_name = current_database()"
        ).fetchone()
        raw = dict(
            cur.execute(
                "SELECT s.array_id, count(*) FROM metrics m JOIN series s ON s.id = m.series_id "
                "GROUP BY 1"
            ).fetchall()
        )
        hourly = dict(
            cur.execute(
                "SELECT s.array_id, count(*) FROM metrics_hourly h "
                "JOIN series s ON s.id = h.series_id GROUP BY 1"
            ).fetchall()
        )
    # Rows not yet checkpointed live in the WAL, so it counts as data too.
    used_bytes = used * block + wal
    weights = {a: raw.get(a, 0) + HOURLY_WEIGHT * hourly.get(a, 0) for a in raw.keys() | hourly}
    total_weight = sum(weights.values())
    arrays = {
        a: {
            "raw_rows": raw.get(a, 0),
            "hourly_rows": hourly.get(a, 0),
            "est_bytes": round(used_bytes * w / total_weight) if total_weight else 0,
        }
        for a, w in weights.items()
    }
    return {
        "file_bytes": db_file,
        "wal_bytes": wal,
        "used_bytes": used_bytes,
        "free_bytes": free * block,
        "total_bytes": total * block,
        "memory_limit": mem_limit,
        "raw_rows": sum(raw.values()),
        "hourly_rows": sum(hourly.values()),
        "arrays": arrays,
    }
