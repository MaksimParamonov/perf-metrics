from datetime import datetime
from pathlib import Path

import duckdb
import pytest

from app.ingest.archive import ExportArchive, Limits
from app.ingest.parsers.export_tool_csv import ParseError, load_csv
from app.ingest.registry import MetricFile, classify

DAY1 = Path(__file__).parent / "fixtures" / "export_day1" / "export_day1"


@pytest.fixture
def cur() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(":memory:")


def _staged(cur: duckdb.DuckDBPyConnection, where: str = "true") -> list[tuple]:
    return cur.execute(
        "SELECT category, subcategory, metric, object_id, ts, value FROM staging "
        f"WHERE {where} ORDER BY ts, object_id"
    ).fetchall()


def test_classify() -> None:
    assert classify(("Cache", "CLPR", "Usage_Rate")) == MetricFile("Cache", "CLPR", "Usage_Rate")
    assert classify(("MPU", "Utilization_Rate")) == MetricFile("MPU", "", "Utilization_Rate")
    assert classify(("export_metadata",)) is None
    assert classify(("a", "b", "c", "d")) is None


def test_cache_storage_system(cur) -> None:
    mf = MetricFile("Cache", "StorageSystem", "Write_Pending_Rate")
    res = load_csv(cur, DAY1 / "Cache/StorageSystem/Write_Pending_Rate.csv", mf)
    assert res.rows == 5 and res.warnings == []
    rows = _staged(cur)
    assert rows[0] == (
        "Cache",
        "StorageSystem",
        "Write_Pending_Rate",
        "Storage System",
        datetime(2026, 11, 10, 23, 57),
        20.0,
    )
    assert rows[-1][4] == datetime(2026, 11, 11, 0, 1)  # crosses midnight


def test_ldev_many_objects_and_sentinel(cur) -> None:
    mf = MetricFile("LDEV", "DP", "Read_Response_Time")
    res = load_csv(cur, DAY1 / "LDEV/DP/Read_Response_Time.csv", mf)
    assert res.rows == 15
    objs = {r[3] for r in _staged(cur)}
    assert objs == {"00:00:01", "00:00:0A", "00:01:FF"}
    # Sentinel is staged as-is; the loader drops it.
    assert {r[5] for r in _staged(cur, "object_id = '00:01:FF'")} == {-3.0}


def test_header_only_file(cur) -> None:
    res = load_csv(cur, DAY1 / "LDEV/Basic/Read_IOPS.csv", MetricFile("LDEV", "Basic", "Read_IOPS"))
    assert res.rows == 0


def test_metric_name_mismatch_warns(cur, tmp_path: Path) -> None:
    f = tmp_path / "X.csv"
    f.write_text('"Date","Time","ID","Other"\n"2026/11/10","10:00","A","1"\n')
    res = load_csv(cur, f, MetricFile("C", "", "X"))
    assert res.rows == 1 and "differs" in res.warnings[0]
    assert _staged(cur)[0][2] == "X"


def test_bad_values_become_null(cur, tmp_path: Path) -> None:
    f = tmp_path / "X.csv"
    f.write_text(
        '"Date","Time","ID","X"\n"2026/11/10","10:00","A",""\n"bad","10:01","A","5"\n'
        '"2026/11/10","10:02"," B ","1.5"\n'
    )
    load_csv(cur, f, MetricFile("C", "", "X"))
    rows = _staged(cur, "true")
    assert (None, 5.0) in [(r[4], r[5]) for r in rows]  # bad date → NULL ts
    assert (datetime(2026, 11, 10, 10, 0), None) in [(r[4], r[5]) for r in rows]
    assert ("B", 1.5) in [(r[3], r[5]) for r in rows]


@pytest.mark.parametrize(
    "content", ["", "garbage\n", '"Date","Time","X"\n', '"Date","Time","ID","X"\n"a","b"\n']
)
def test_unreadable_files_raise(cur, tmp_path: Path, content: str) -> None:
    f = tmp_path / "X.csv"
    f.write_text(content)
    with pytest.raises(ParseError):
        load_csv(cur, f, MetricFile("C", "", "X"))


def test_parse_from_real_layout_archive(cur, day1_archive: Path, tmp_path: Path) -> None:
    """End to end through the nested-zip reader."""
    total = 0
    for member in ExportArchive(day1_archive, tmp_path / "w", Limits(10**8, 1000)):
        mf = classify(member.parts)
        if mf:
            total += load_csv(cur, member.path, mf).rows
    cats = {r[0] for r in cur.execute("SELECT DISTINCT category FROM staging").fetchall()}
    assert cats == {"Cache", "MPU", "LDEV", "Port", "LU"}
    assert total == cur.execute("SELECT count(*) FROM staging").fetchone()[0]
