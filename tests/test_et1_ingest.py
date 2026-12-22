"""ET1 parser and loader on the anonymized fixtures."""

import io
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from app.db.connection import Database
from app.ingest.archive import Limits
from app.ingest.loader import IngestOptions, ingest_archive
from app.ingest.parsers.et1_csv import map_file, read_preamble
from app.ingest.parsers.export_tool_csv import ParseError
from app.ingest.units import unit_info
from app.services import query
from tests.conftest import ET1_FIXTURES, build_et1_archive

LIMITS = Limits(max_total_bytes=10**8, max_entries=1000)

# The real headers of the two system files (§6c); values masked.
REMOTE_COPY = (
    'RemoteCopy.csv\n"Serial number : 12345(VSP 5200, 5600, 5200H, 5600H)"\n'
    "From : 2026/08/19 08:34\nTo   : 2026/08/20 08:34\nsampling rate : 1\n\n"
    '"No.","time","All RIO","All Write","RIO Error","Initial Copy RIO",'
    '"Initial Copy Transfer(KB/s)","Initial Copy Response(ms)","Update Copy RIO",'
    '"Update Copy Transfer(KB/s)","Update Copy Response(ms)","Pair Synchronized(%)",'
    '"Out of Sync Tracks"\n'
    '"1","2026/08/19 08:35",-4,-4,-4,-4,-4,-4,-4,-4,-4,-4,-4\n'
    '"2","2026/08/19 08:36",10,5,0,1,200,3,4,800,2,100,7\n'
)


@pytest.fixture
def db() -> Database:
    return Database(":memory:")


def _ingest(db: Database, path: Path, tmp_path: Path, **kw):
    return ingest_archive(db, path, tmp_path / "work", IngestOptions(limits=LIMITS, **kw))


def _rows(db: Database, sql: str, params=None) -> list[tuple]:
    with db.read() as cur:
        return cur.execute(sql, params or []).fetchall()


def _series(db: Database, category: str, metric: str, sub: str | None = None) -> list[tuple]:
    """(object_id, points, interval_sec) per series of an ET1 metric (of one subcategory)."""
    return _rows(
        db,
        "SELECT s.object_id, count(m.ts), any_value(s.interval_sec) FROM series s "
        "LEFT JOIN metrics m ON m.series_id = s.id WHERE s.source = 'et1' AND s.category = ? "
        "AND s.metric = ? AND (? IS NULL OR s.subcategory = ?) "
        "GROUP BY s.object_id ORDER BY s.object_id",
        [category, metric, sub, sub],
    )


def _csv_upload(tmp_path: Path, text: str, name: str = "17-abc.zip") -> Path:
    path = tmp_path / name  # stored upload name; content is a bare CSV
    path.write_text(text, encoding="ascii", newline="")
    return path


# ---- the fixture archive (acceptance criteria) ----------------------------------------------


@pytest.fixture
def loaded(db: Database, et1_export: Path, tmp_path: Path):
    return _ingest(db, et1_export, tmp_path)


def test_array_and_source(db: Database, loaded) -> None:
    assert (loaded.source, loaded.serial, loaded.model) == (
        "et1",
        "12345",
        "VSP 5200, 5600, 5200H, 5600H",
    )
    assert loaded.interval_sec == 60
    assert _rows(db, "SELECT DISTINCT source FROM series") == [("et1",)]


def test_lu_objects_and_points(db: Database, loaded) -> None:
    """3 blocks × 4 LUs: block 1 has values, blocks 2–3 only -4/-5 → those LUs do not exist."""
    rows = _series(db, "LU", "LU_IOPS")
    assert [r[0] for r in rows] == [f"CL3-A.01(hostgrp01).{i}" for i in range(4)]
    assert sum(r[1] for r in rows) == 12
    assert _rows(db, "SELECT count(*) FROM series WHERE object_id LIKE '%hostgrp02%'") == [(0,)]


def test_timestamps_stored_as_given(db: Database, loaded) -> None:
    """End of the interval, as in the file: the first value of LU .0 is at 09:09 (33)."""
    first = _rows(
        db,
        "SELECT m.ts, m.value FROM metrics m JOIN series s ON s.id = m.series_id "
        "WHERE s.object_id = 'CL3-A.01(hostgrp01).0' ORDER BY m.ts LIMIT 1",
    )
    assert first == [(datetime(2026, 8, 19, 9, 9), 33.0)]


def test_base_and_suffix_files_form_one_metric(db: Database, loaded) -> None:
    rows = _series(db, "PhyMPU", "PHY_Short_Cache_Usage_Rate")
    assert [r[0] for r in rows] == ["ALL", "MPU-010/00(CLPR0)", "MPU-010/01(CLPR1)"]
    assert [r[1] for r in rows] == [4, 4, 4]


def test_ldev_per_cu(db: Database, loaded) -> None:
    rows = _series(db, "LDEVEachOfCU", "LDEV_IOPS")
    assert len(rows) == 8 and sum(r[1] for r in rows) == 24
    assert rows[0][0] == "00:0A:00X"


def test_mp_two_blocks(db: Database, loaded) -> None:
    rows = _series(db, "PhyProc", "PHY_Short_MP", "MP")
    assert len(rows) == 6 and sum(r[1] for r in rows) == 18
    assert {r[0].split(".")[0] for r in rows} == {"MPU-010", "MPU-310"}


def test_mp_aggregated_per_mpu(db: Database, loaded) -> None:
    """Subcategory MPU: one object per MPU, the mean of its cores; cores stay under MP."""
    assert _rows(
        db, "SELECT DISTINCT subcategory FROM series WHERE category = 'PhyProc' ORDER BY 1"
    ) == [("MP",), ("MPU",)]
    assert [r[:2] for r in _series(db, "PhyProc", "PHY_Short_MP", "MPU")] == [
        ("MPU-010", 3), ("MPU-310", 3)
    ]  # fmt: skip
    rows = _rows(
        db,
        "SELECT s.object_id, round(m.value, 3) FROM metrics m JOIN series s ON s.id = m.series_id "
        "WHERE s.subcategory = 'MPU' AND m.ts = TIMESTAMP '2026-08-19 09:51' ORDER BY 1",
    )
    assert rows == [("MPU-010", 38.667), ("MPU-310", 41.333)]  # (41+39+36)/3, (42+40+42)/3


def test_fifteen_minute_file(db: Database, loaded) -> None:
    rows = _series(db, "PhyLDEV", "PHY_Long_LDEV")
    assert [r[0] for r in rows][:2] == ["1-1/00:A0:20", "1-1/00:A0:21"]
    assert {r[2] for r in rows} == {900}
    assert {r[2] for r in _series(db, "PhyProc", "PHY_Short_MP")} == {60}


def test_negatives_dropped_without_warnings(db: Database, loaded) -> None:
    assert loaded.skipped_negative > 0
    assert _rows(db, "SELECT count(*) FROM metrics WHERE value < 0") == [(0,)]
    assert not [w for w in loaded.warnings if "negative" in w[1] or "invalid" in w[1]]


def test_units(db: Database, loaded) -> None:
    units = dict(
        _rows(db, "SELECT metric, unit FROM metric_catalog WHERE source = 'et1' ORDER BY 1")
    )
    assert units["LU_IOPS"] == "IOPS"
    assert units["PHY_Short_MP"] == "%"
    assert units["PHY_Short_Cache_Usage_Rate"] == "%"
    assert units["PHY_Long_LDEV"] is None


def test_query_service_reads_et1(db: Database, loaded) -> None:
    aid = loaded.array_id
    cats = {c["category"] for c in query.categories(db, aid, "et1")}
    assert cats == {"LDEVEachOfCU", "LU", "PhyLDEV", "PhyMPU", "PhyProc"}
    assert query.categories(db, aid) == []  # nothing from ET2
    key = query.SeriesKey("PhyMPU", "", "PHY_Short_Cache_Usage_Rate", "et1")
    body = query.series(db, aid, key, ["ALL"], datetime(2026, 8, 19, 13), datetime(2026, 8, 19, 14))
    assert body["unit"] == "%" and body["interval_sec"] == 60
    values = [v for _, v in body["series"][0]["points"] if v is not None]
    assert values == [76.0, 77.0, 77.0, 76.0]


# ---- re-upload, other layouts, both formats ------------------------------------------------


def test_reupload_adds_no_duplicates(db: Database, et1_export: Path, tmp_path: Path) -> None:
    _ingest(db, et1_export, tmp_path)
    before = _rows(db, "SELECT count(*) FROM metrics")[0][0]
    again = build_et1_archive(tmp_path / "again.zip", zipped=False)
    _ingest(db, again, tmp_path)
    assert _rows(db, "SELECT count(*) FROM metrics")[0][0] == before
    dups = (
        "SELECT count(*) FROM (SELECT series_id, ts FROM metrics GROUP BY ALL HAVING count(*) > 1)"
    )
    assert _rows(db, dups) == [(0,)]


def test_same_serial_from_both_tools(db: Database, make_archive, et1_export, tmp_path) -> None:
    """One array, two sources, never one series; the ET2 model is not replaced by ET1's."""
    et2 = _ingest(db, make_archive(serial="12345"), tmp_path)
    et1 = _ingest(db, et1_export, tmp_path)
    assert et1.array_id == et2.array_id
    assert _rows(db, "SELECT count(*), any_value(model) FROM arrays") == [(1, et2.model)]
    assert dict(_rows(db, "SELECT source, count(*) > 0 FROM series GROUP BY 1")) == {
        "et1": True,
        "et2": True,
    }
    # Both have LU-like categories; the keys never collide across sources.
    assert _rows(
        db,
        "SELECT count(*) FROM (SELECT array_id, category, subcategory, metric, object_id "
        "FROM series GROUP BY ALL HAVING count(DISTINCT source) > 1)",
    ) == [(0,)]


def test_et1_model_fills_an_empty_one(db: Database, et1_export, tmp_path) -> None:
    with db.transaction() as cur:
        cur.execute("INSERT INTO arrays (serial) VALUES ('12345')")
    _ingest(db, et1_export, tmp_path)
    assert _rows(db, "SELECT model FROM arrays") == [("VSP 5200, 5600, 5200H, 5600H",)]


def test_single_dat_zip(db: Database, tmp_path: Path) -> None:
    path = tmp_path / "PhyProc_dat.ZIP"
    with zipfile.ZipFile(path, "w") as zf:
        zf.write(ET1_FIXTURES / "PhyProc_dat" / "PHY_Short_MP.csv", "PhyProc_dat/PHY_Short_MP.csv")
    _ingest(db, path, tmp_path)
    assert len(_series(db, "PhyProc", "PHY_Short_MP", "MP")) == 6


def test_single_csv_category_from_name(db: Database, tmp_path: Path) -> None:
    text = (ET1_FIXTURES / "LDEVEachOfCU_dat" / "LDEV_IOPS" / "LDEV_IOPS0A.csv").read_text()
    res = _ingest(db, _csv_upload(tmp_path, text), tmp_path)
    assert res.files == 1
    assert len(_series(db, "LDEVEachOfCU", "LDEV_IOPS")) == 8


def test_system_file_columns_are_metrics(db: Database, tmp_path: Path) -> None:
    _ingest(db, _csv_upload(tmp_path, REMOTE_COPY), tmp_path)
    rows = _rows(
        db,
        "SELECT s.metric, s.object_id, m.value, c.unit FROM series s "
        "JOIN metrics m ON m.series_id = s.id JOIN metric_catalog c "
        "ON c.source = s.source AND c.category = s.category AND c.metric = s.metric "
        "WHERE s.category = 'RemoteCopy' ORDER BY s.metric",
    )
    got = {m: (o, v, u) for m, o, v, u in rows}
    assert len(got) == 11
    assert got["Initial Copy Transfer"] == ("ALL", 200.0, "KB/s")
    assert got["Initial Copy Response"] == ("ALL", 3.0, "ms")
    assert got["Pair Synchronized"] == ("ALL", 100.0, "%")
    assert got["All RIO"] == ("ALL", 10.0, "IOPS")
    assert got["Out of Sync Tracks"] == ("ALL", 7.0, "count")


def test_crlf_and_ragged_rows(db: Database, tmp_path: Path) -> None:
    text = (ET1_FIXTURES / "PhyProc_dat" / "PHY_Short_MP.csv").read_text()
    lines = text.splitlines()
    lines[-1] = lines[-1].rsplit(",", 1)[0]  # last row lacks its last value
    res = _ingest(db, _csv_upload(tmp_path, "\r\n".join(lines) + "\r\n"), tmp_path)
    assert sum(r[1] for r in _series(db, "PhyProc", "PHY_Short_MP", "MP")) == 17
    assert any("shorter than their block header" in w for _, w in res.warnings)


def test_non_numeric_cells_are_invalid(db: Database, tmp_path: Path) -> None:
    text = (ET1_FIXTURES / "PhyProc_dat" / "PHY_Short_MP.csv").read_text()
    text = text.replace(
        '"79","2026/08/19 09:53",30,', '"79","2026/08/19 09:53",Open-Target;LDEV;1,'
    )
    res = _ingest(db, _csv_upload(tmp_path, text), tmp_path)
    assert res.skipped_invalid == 1
    assert sum(r[1] for r in _series(db, "PhyProc", "PHY_Short_MP", "MP")) == 17
    # The MPU mean of that minute uses the two cores that have a value.
    assert _rows(
        db,
        "SELECT m.value FROM metrics m JOIN series s ON s.id = m.series_id WHERE "
        "s.object_id = 'MPU-010' AND m.ts = TIMESTAMP '2026-08-19 09:53'",
    ) == [(29.5,)]


def test_serial_mismatch_skips_file(db: Database, tmp_path: Path) -> None:
    other = (ET1_FIXTURES / "PhyProc_dat" / "PHY_Short_MP.csv").read_text().replace("12345", "999")
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.write(ET1_FIXTURES / "LU_dat" / "LU_IOPS.csv", "LU_dat/LU_IOPS.csv")
        zf.writestr("PhyProc_dat/PHY_Short_MP.csv", other)
    res = _ingest(db, path, tmp_path)
    assert any("serial 999 differs" in w for _, w in res.warnings)
    assert _series(db, "PhyProc", "PHY_Short_MP") == []


# ---- pure helpers -------------------------------------------------------------------------


def test_read_preamble(tmp_path: Path) -> None:
    pre = read_preamble(ET1_FIXTURES / "PhyLDEV_dat" / "PHY_Long_LDEV_1-1.csv")
    assert (pre.name, pre.serial, pre.sampling_min) == ("PHY_Long_LDEV_1-1.csv", "12345", 15)
    assert (pre.start, pre.end) == (datetime(2026, 8, 19, 7, 0), datetime(2026, 8, 20, 7, 0))
    bad = tmp_path / "x.csv"
    bad.write_text("x.csv\nhello\n")
    with pytest.raises(ParseError, match="Serial number"):
        read_preamble(bad)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("PhyMPU", None, "PHY_Short_Write_Pending_Rate_MPU-320"),
         ("PhyMPU", "PHY_Short_Write_Pending_Rate", "MPU-320", False)),
        (("PhyLDEV", None, "PHY_Short_LDEV_SI_17-5"),
         ("PhyLDEV", "PHY_Short_LDEV_SI", "17-5", False)),
        (("LDEVEachOfCU", "LDEV_Read_Hit", "LDEV_Read_HitAC"),
         ("LDEVEachOfCU", "LDEV_Read_Hit", None, False)),
        (("UniversalReplicator", None, "UniversalReplicator"),
         ("UniversalReplicator", "UniversalReplicator", None, True)),
        (("Port", None, "Port_IOPS"), ("Port", "Port_IOPS", None, False)),
        (("PhyMPU", None, "PHY_Long_HIE_ISW"), ("PhyMPU", "PHY_Long_HIE_ISW", None, False)),
        ((None, None, "URLDEV_Write_RecordAC"), ("URLDEV", "URLDEV_Write_Record", None, False)),
        ((None, None, "PHY_Short_MP"), ("PhyProc", "PHY_Short_MP", None, False)),
        ((None, None, "whatever"), ("Unknown", "whatever", None, False)),
    ],
)  # fmt: skip
def test_map_file(args: tuple, expected: tuple) -> None:
    fmap, _ = map_file(*args)
    assert (fmap.category, fmap.metric, fmap.prefix, fmap.system) == expected


@pytest.mark.parametrize(
    ("category", "metric", "unit", "display", "factor"),
    [
        ("LDEVEachOfCU", "LDEV_Response", "µs", "ms", 0.001),
        ("Port", "Port_Initiator_Response", "µs", "ms", 0.001),
        ("URJNL", "URJNL_M-JNL_Asynchronous_Copy_Response", "ms", "ms", 1.0),
        ("RemoteCopy", "Update Copy Response", "ms", "ms", 1.0),
        ("LDEVEachOfCU", "LDEV_TransRate", "KB/s", "KB/s", 1.0),
        ("Port", "Port_KBPS", "KB/s", "KB/s", 1.0),
        ("URLU", "URLU_Write_Transfer", "KB/s", "KB/s", 1.0),
        ("LDEVEachOfCU", "LDEV_D2CR_Trans", "count/s", "count/s", 1.0),
        ("LDEVEachOfCU", "LDEV_Rnd_Read_IOPS", "IOPS", "IOPS", 1.0),
        ("RCLU", "RCLU_RIO_Error", "count", "count", 1.0),
        ("RCLU", "RCLU_All_RIO", "IOPS", "IOPS", 1.0),
        ("URJNL", "URJNL_Write_Record", "IOPS", "IOPS", 1.0),
        ("URJNL", "URJNL_R-JNL_Asynchronous_Journal", "count", "count", 1.0),
        ("URJNL", "URJNL_M-JNL_Data_Used_Rate", "%", "%", 1.0),
        ("RCLDEV", "RCLDEV_Pair_Synchronized", "%", "%", 1.0),
        ("PhyProc", "PHY_Long_MP", "%", "%", 1.0),
        ("PhyMPU", "PHY_Short_MPU_HIE", "%", "%", 1.0),
        ("PhyMPU", "PHY_Cache_Allocate", "MB", "MB", 1.0),
        ("PhyLDEV", "PHY_Short_LDEV_SI", None, None, 1.0),
    ],
)
def test_et1_units(category, metric, unit, display, factor) -> None:
    info = unit_info(category, metric, "et1")
    assert (info.source, info.unit, info.factor) == (unit, display, factor)


def test_metric_split_over_flushes_keeps_all_rows(db: Database, tmp_path: Path) -> None:
    """One metric spread over several files (per-CU, per-MPU) must survive staging flushes
    between its files: a later flush must not range-replace rows of the same upload."""
    path = build_et1_archive(tmp_path / "a.zip", only={"PhyMPU"})
    cu_a = (ET1_FIXTURES / "LDEVEachOfCU_dat" / "LDEV_IOPS" / "LDEV_IOPS0A.csv").read_text()
    cu_b = cu_a.replace("LDEV_IOPS0A.csv", "LDEV_IOPS0B.csv").replace(":0A:", ":0B:")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as inner:  # two CUs of one metric, as in a real export
        inner.writestr("LDEV_IOPS/LDEV_IOPS0A.csv", cu_a)
        inner.writestr("LDEV_IOPS/LDEV_IOPS0B.csv", cu_b)
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("root/monitor/out/LDEVEachOfCU_dat/LDEV_IOPS.ZIP", buf.getvalue())
    _ingest(db, path, tmp_path, flush_rows=1)  # flush after every file
    assert sum(r[1] for r in _series(db, "PhyMPU", "PHY_Short_Cache_Usage_Rate")) == 12
    assert len(_series(db, "LDEVEachOfCU", "LDEV_IOPS")) == 16


def test_reupload_replaces_values(db: Database, tmp_path: Path) -> None:
    """Range replace still works across uploads: changed values win, nothing doubles."""
    _ingest(db, build_et1_archive(tmp_path / "a.zip", only={"PhyProc"}), tmp_path, flush_rows=1)
    changed = tmp_path / "b.zip"
    text = (ET1_FIXTURES / "PhyProc_dat" / "PHY_Short_MP.csv").read_text()
    with zipfile.ZipFile(changed, "w") as zf:
        zf.writestr("PhyProc_dat/PHY_Short_MP.csv", text.replace(",41,39,36", ",1,2,3"))
    _ingest(db, changed, tmp_path, flush_rows=1)
    rows = _rows(
        db,
        "SELECT s.object_id, m.value FROM metrics m JOIN series s ON s.id = m.series_id "
        "WHERE m.ts = TIMESTAMP '2026-08-19 09:51' AND s.object_id LIKE 'MPU-010%' ORDER BY 1",
    )
    assert rows == [("MPU-010", 2.0), ("MPU-010.MP010-00", 1.0), ("MPU-010.MP010-01", 2.0),
                    ("MPU-010.MP010-02", 3.0)]  # fmt: skip
    assert sum(r[1] for r in _series(db, "PhyProc", "PHY_Short_MP", "MP")) == 18


def test_csv_twice_in_an_upload_stored_once(db: Database, tmp_path: Path) -> None:
    """The same CSV in two places of one archive (and across flushes) is stored once."""
    text = (ET1_FIXTURES / "PhyProc_dat" / "PHY_Short_MP.csv").read_text()
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("PhyProc_dat/PHY_Short_MP.csv", text)
        zf.writestr("copy/PhyProc_dat/PHY_Short_MP.csv", text)
    for flush_rows in (1, 10**6):  # duplicate in another flush, then in the same flush
        _ingest(db, path, tmp_path, flush_rows=flush_rows)
        dup = _rows(
            db,
            "SELECT count(*) FROM (SELECT series_id, ts FROM metrics GROUP BY ALL "
            "HAVING count(*) > 1)",
        )
        assert dup == [(0,)]
        assert sum(r[1] for r in _series(db, "PhyProc", "PHY_Short_MP", "MP")) == 18


def test_bad_file_in_a_batch_costs_only_itself(db: Database, tmp_path: Path) -> None:
    """Files of one container are parsed in one statement; if it fails (here: invalid UTF-8
    in one file), each file is retried alone and only the bad one is skipped."""
    base = (ET1_FIXTURES / "PhyMPU_dat" / "PHY_Short_Cache_Usage_Rate.csv").read_bytes()
    suffix = (ET1_FIXTURES / "PhyMPU_dat" / "PHY_Short_Cache_Usage_Rate_MPU-010.csv").read_bytes()
    broken = suffix.replace(b"MPU-010", b"MPU-020").replace(b"99,62", b"\xff\xfe,62")
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("PhyMPU_dat/PHY_Short_Cache_Usage_Rate.csv", base)
        zf.writestr("PhyMPU_dat/PHY_Short_Cache_Usage_Rate_MPU-010.csv", suffix)
        zf.writestr("PhyMPU_dat/PHY_Short_Cache_Usage_Rate_MPU-020.csv", broken)
    res = _ingest(db, path, tmp_path)
    objs = [r[0] for r in _series(db, "PhyMPU", "PHY_Short_Cache_Usage_Rate")]
    assert objs == ["ALL", "MPU-010/00(CLPR0)", "MPU-010/01(CLPR1)"]
    assert res.files == 2
    bad = [w for p, w in res.warnings if p.endswith("MPU-020.csv")]
    assert bad and bad[0].startswith("unreadable file skipped")
