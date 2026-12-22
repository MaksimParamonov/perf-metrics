import csv
from pathlib import Path

import pytest

from app.db.connection import Database
from app.ingest.units import UnitInfo, infer_unit, sync_catalog, unit_info


@pytest.mark.parametrize(
    ("category", "metric", "unit"),
    [
        ("LDEV", "Read_Transfer_Rate", "KB/s"),
        ("LDEV", "XCOPY_Read_Transfer_Rate", "KB/s"),
        ("UR", "Initial_Copy_Transfer_Rate", "KB/s"),
        ("LDEV", "Read_Response_Time", "µs"),
        ("UR", "Master_JNL_RIO_Response_Time", "µs"),
        ("Port", "Total_Average_Connected_Time", "µs"),
        ("Port", "Average_CMR_Delay", "µs"),
        ("LDEV", "Random_Read_IOPS", "IOPS"),
        ("TrueCopy", "Update_Copy_RIOPS", "IOPS"),
        ("UR", "Master_JNL_RIOPS", "IOPS"),
        ("PortError", "Bad_CRC_Count", "count"),
        ("UR", "Master_JNL_Journal_Count", "count"),
        ("TrueCopy", "Differential_Track", "count"),
        ("Cache", "Used_Size", "MB"),
        ("Cache", "Write_Pending_Rate", "%"),
        ("LDEV", "Read_Hit_Rate", "%"),
        ("LDEV", "Utilization_Rate_SI", "%"),
        ("MPU", "Utilization_Rate_LDEV_TOP20", "%"),
        ("MPU", "Asynchronous_Processing_GC", "%"),
        ("MPU", "Open_Target", "%"),
        ("AccessPath", "Encryption_Module_DATA_XFR_Rate", "%"),
        ("AccessPath", "Compress_Accelerator_Comp_Rate", "%"),
        ("TrueCopy", "Pair_Synchronous_Rate", "%"),
        ("LDEV", "Backend_Transfer_Count_Total", None),
        ("LDEV", "Cache_to_Drive", None),
        ("Port", "MF_Port_Open_Exchanges", None),
        ("Other", "Backend", None),
        ("AccessPath", "HIE_ISW_Usage_Rate", None),  # values up to ~276k: not %
        ("AccessPath", "MPU_HIE_Usage_Rate", None),
        ("AccessPath", "MF_DMA_Usage_Rate", "%"),
    ],
)
def test_infer_unit(category: str, metric: str, unit: str | None) -> None:
    assert infer_unit(category, metric) == unit


@pytest.mark.parametrize(
    ("category", "metric", "expected"),
    [
        ("LDEV", "Read_Response_Time", UnitInfo("µs", "ms", 0.001)),
        ("Port", "Total_Average_Connected_Time", UnitInfo("µs", "ms", 0.001)),
        ("Port", "Total_Transfer_Rate", UnitInfo("KB/s", "KB/s", 1.0)),
        ("LDEV", "Cache_to_Drive", UnitInfo(None, None, 1.0)),
    ],
)
def test_unit_info(category: str, metric: str, expected: UnitInfo) -> None:
    assert unit_info(category, metric) == expected


def test_sync_catalog_fixes_stale_rows() -> None:
    db = Database(":memory:")
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO metric_catalog (category, metric, unit, source_unit, factor) "
            "VALUES ('LDEV', 'Read_Response_Time', 'µs', 'µs', 1), "
            "('Cache', 'Usage_Rate', '%', '%', 1)"
        )
        assert sync_catalog(cur) == 1
        rows = cur.execute("SELECT metric, unit, factor FROM metric_catalog ORDER BY 1").fetchall()
    assert rows == [("Read_Response_Time", "ms", 0.001), ("Usage_Rate", "%", 1.0)]


def test_every_known_metric_has_its_unit() -> None:
    """All 229 metric names of the real B85 exports (incl. LU and the header-only TrueCopy/UR files)
    with their expected units. A rule change that moves any metric must update this list on purpose.
    Names only, no data: tests/fixtures/metric_units.csv."""
    path = Path(__file__).parent / "fixtures" / "metric_units.csv"
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 229
    wrong = []
    for r in rows:
        info = unit_info(r["category"], r["metric"])
        if (info.source or "", info.unit or "") != (r["source_unit"], r["display_unit"]):
            wrong.append((r["category"], r["metric"], info))
    assert wrong == []
