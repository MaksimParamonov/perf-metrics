from pathlib import Path

import pytest

from app.db.connection import Database
from app.db.migrations import MIGRATIONS, current_version, migrate


def test_migrate_fresh_db() -> None:
    db = Database(":memory:")
    with db.read() as cur:
        assert current_version(cur) == len(MIGRATIONS)
        rows = cur.execute("SELECT table_name FROM information_schema.tables").fetchall()
        tables = {r[0] for r in rows}
    assert {"arrays", "uploads", "series", "metrics", "metric_catalog"} <= tables


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "m.duckdb"
    Database(path).close()
    db = Database(path)
    with db.read() as cur:
        assert migrate(cur) == len(MIGRATIONS)
        assert cur.execute("SELECT count(*) FROM schema_version").fetchone()[0] == len(MIGRATIONS)


def test_transaction_rolls_back_on_error() -> None:
    db = Database(":memory:")
    with pytest.raises(RuntimeError), db.transaction() as cur:
        cur.execute("INSERT INTO arrays (serial) VALUES ('1')")
        raise RuntimeError("boom")
    with db.read() as cur:
        assert cur.execute("SELECT count(*) FROM arrays").fetchone()[0] == 0


def test_series_unique_key() -> None:
    db = Database(":memory:")
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO series (array_id, category, subcategory, metric, object_id) "
            "VALUES (1, 'Cache', 'CLPR', 'Usage_Rate', 'MPU-010/00')"
        )
    with pytest.raises(Exception, match="(?i)constraint"), db.transaction() as cur:
        cur.execute(
            "INSERT INTO series (array_id, category, subcategory, metric, object_id) "
            "VALUES (1, 'Cache', 'CLPR', 'Usage_Rate', 'MPU-010/00')"
        )


def test_upgrade_v1_catalog(tmp_path: Path) -> None:
    """A v1 DB keeps its catalog rows; v2 adds source_unit/factor; startup re-syncs units."""
    import duckdb

    path = tmp_path / "v1.duckdb"
    conn = duckdb.connect(str(path))
    conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    conn.execute(MIGRATIONS[0])
    conn.execute("INSERT INTO schema_version VALUES (1)")
    conn.execute("INSERT INTO metric_catalog VALUES ('LDEV', 'Write_Response_Time', 'µs')")
    conn.close()

    db = Database(path)
    with db.read() as cur:
        assert current_version(cur) == len(MIGRATIONS)
        row = cur.execute("SELECT unit, source_unit, factor FROM metric_catalog").fetchone()
    assert row == ("ms", "µs", 0.001)
    db.close()


def test_memory_limit_applied(tmp_path: Path) -> None:
    db = Database(tmp_path / "m.duckdb", "512MB")
    with db.read() as cur:
        limit = cur.execute("SELECT current_setting('memory_limit')").fetchone()[0]
    db.close()
    assert limit == "488.2 MiB"  # DuckDB reads MB as 10^6 bytes, shows MiB
