"""Schema migrations. Version is kept in the schema_version table."""

import logging
from pathlib import Path

import duckdb

log = logging.getLogger(__name__)

SCHEMA_DIR = Path(__file__).parent

# Ordered list: index + 1 = schema version after applying the script.
MIGRATIONS: list[str] = [
    (SCHEMA_DIR / "schema.sql").read_text(encoding="utf-8"),
    (SCHEMA_DIR / "schema_v2.sql").read_text(encoding="utf-8"),
    (SCHEMA_DIR / "schema_v3.sql").read_text(encoding="utf-8"),
    (SCHEMA_DIR / "schema_v4.sql").read_text(encoding="utf-8"),
    (SCHEMA_DIR / "schema_v5.sql").read_text(encoding="utf-8"),
    (SCHEMA_DIR / "schema_v6.sql").read_text(encoding="utf-8"),
    (SCHEMA_DIR / "schema_v7.sql").read_text(encoding="utf-8"),
]


def current_version(conn: duckdb.DuckDBPyConnection) -> int:
    exists = conn.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_name = 'schema_version'"
    ).fetchone()[0]
    if not exists:
        return 0
    row = conn.execute("SELECT max(version) FROM schema_version").fetchone()
    return row[0] or 0


def migrate(conn: duckdb.DuckDBPyConnection) -> int:
    """Apply pending migrations. Returns the resulting version."""
    version = current_version(conn)
    for target, script in enumerate(MIGRATIONS[version:], start=version + 1):
        log.info("Applying schema migration %d", target)
        conn.execute("BEGIN TRANSACTION")
        try:
            if target == 1:
                conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
            conn.execute(script)
            conn.execute("INSERT INTO schema_version VALUES (?)", [target])
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        version = target
    return version
