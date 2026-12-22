"""ET1 containers: every accepted shape, skipping, safety limits."""

import io
import stat
import zipfile
from pathlib import Path

import pytest

from app.ingest.archive import ArchiveError, Limits
from app.ingest.et1_archive import Et1Archive, classify, container_category
from tests.conftest import ET1_FIXTURES, build_et1_archive

LIMITS = Limits(max_total_bytes=10**8, max_entries=1000)

# (category, group, stem) of every fixture CSV.
ALL = {
    ("LDEVEachOfCU", "LDEV_IOPS", "LDEV_IOPS0A"),
    ("LU", None, "LU_IOPS"),
    ("PhyLDEV", None, "PHY_Long_LDEV_1-1"),
    ("PhyMPU", None, "PHY_Short_Cache_Usage_Rate"),
    ("PhyMPU", None, "PHY_Short_Cache_Usage_Rate_MPU-010"),
    ("PhyProc", None, "PHY_Short_MP"),
}


def _walk(path: Path, tmp_path: Path, limits: Limits = LIMITS, **kw) -> list[tuple]:
    reader = Et1Archive(path, tmp_path / "work", limits, **kw)
    out = []
    for f in reader:
        assert f.path.exists()
        out.append((f.category, f.group, f.stem, f.path.read_bytes()[:12]))
    return out


def _keys(rows: list[tuple]) -> set[tuple]:
    return {r[:3] for r in rows}


def _zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


CSV = (ET1_FIXTURES / "PhyProc_dat" / "PHY_Short_MP.csv").read_bytes()


# ---- classify -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (("root", "monitor", "out", "LU_dat", "LU_dat", "LU_IOPS.csv"), ("LU", None, "LU_IOPS")),
        (
            ("out", "LDEVEachOfCU_dat", "LDEV_IOPS.ZIP", "LDEV_IOPS", "LDEV_IOPS0A.csv"),
            ("LDEVEachOfCU", "LDEV_IOPS", "LDEV_IOPS0A"),
        ),
        (  # CU made of letters only: the group, not a hex regex, finds the metric
            ("RCLDEV_dat", "RCLDEV_RIO_Error", "RCLDEV_RIO_ErrorAC.csv"),
            ("RCLDEV", "RCLDEV_RIO_Error", "RCLDEV_RIO_ErrorAC"),
        ),
        (  # CSVs at the root of the per-metric zip
            ("LDEVEachOfCU_dat", "LDEV_IOPS.zip", "LDEV_IOPS0A.csv"),
            ("LDEVEachOfCU", "LDEV_IOPS", "LDEV_IOPS0A"),
        ),
        (  # doubly nested after Windows "Extract"
            ("PhyMPU_dat", "PhyMPU_dat", "PHY_Long_MPU_HIE.csv"),
            ("PhyMPU", None, "PHY_Long_MPU_HIE"),
        ),
        (("PHY_Short_MP.csv",), (None, None, "PHY_Short_MP")),
        (("misc", "PHY_Short_MP.csv"), (None, None, "PHY_Short_MP")),
    ],
)
def test_classify(parts: tuple[str, ...], expected: tuple) -> None:
    assert classify(parts) == expected


def test_container_category() -> None:
    assert container_category(("root", "out", "LU_dat.ZIP")) == "LU"
    assert container_category(("out", "LDEVEachOfCU_dat", "LDEV_IOPS.ZIP")) == "LDEVEachOfCU"
    assert container_category(("out", "something.zip")) is None


# ---- accepted shapes ------------------------------------------------------------------------


def test_outer_zip_real_layout(et1_export: Path, tmp_path: Path) -> None:
    rows = _walk(et1_export, tmp_path)
    assert _keys(rows) == ALL
    # Each temp file holds its CSV: the preamble starts with the file name.
    assert all(r[3] == f"{r[2]}.csv\n".encode()[:12] for r in rows)


def test_folders_without_zips(tmp_path: Path) -> None:
    path = build_et1_archive(tmp_path / "extracted.zip", zipped=False)
    assert _keys(_walk(path, tmp_path)) == ALL


def test_doubly_nested_folder(tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.zip", {"PhyProc_dat/PhyProc_dat/PHY_Short_MP.csv": CSV})
    assert _keys(_walk(path, tmp_path)) == {("PhyProc", None, "PHY_Short_MP")}


def test_single_dat_zip_upload(tmp_path: Path) -> None:
    """An uploaded `PhyProc_dat.ZIP` is stored under a generated name: the inner folder names
    the category."""
    path = _zip(tmp_path / "17-abc.zip", {"PhyProc_dat/PHY_Short_MP.csv": CSV})
    assert _keys(_walk(path, tmp_path)) == {("PhyProc", None, "PHY_Short_MP")}


def test_single_csv_named_by_preamble(tmp_path: Path) -> None:
    path = tmp_path / "17-abc.zip"  # stored name; the content is a bare CSV
    path.write_bytes(CSV)
    rows = _walk(path, tmp_path)
    assert _keys(rows) == {(None, None, "PHY_Short_MP")}
    assert path.exists()  # the upload itself is not a temp file of the walker


def test_double_zipped_export(et1_export: Path, tmp_path: Path) -> None:
    """The user zipped the export zip once more: one extra level is still allowed."""
    path = _zip(tmp_path / "again.zip", {"out_net.zip": et1_export.read_bytes()})
    assert _keys(_walk(path, tmp_path)) == ALL


def test_empty_dat_folder_and_other_files(tmp_path: Path) -> None:
    path = _zip(
        tmp_path / "a.zip",
        {
            "out/PhyExLDEV_dat/": b"",
            "out/readme.txt": b"hi",
            "out/PhyProc_dat/PHY_Short_MP.csv": CSV,
        },
    )
    reader = Et1Archive(path, tmp_path / "work", LIMITS)
    assert {(f.category, f.stem) for f in reader} == {("PhyProc", "PHY_Short_MP")}
    assert reader.ignored == ["out/readme.txt"]


def test_temp_files_removed(et1_export: Path, tmp_path: Path) -> None:
    _walk(et1_export, tmp_path)
    assert list((tmp_path / "work").iterdir()) == []


# ---- skipping ------------------------------------------------------------------------------


def test_skipped_category_is_never_opened(et1_export: Path, tmp_path: Path) -> None:
    """A corrupt LU_dat.ZIP does not matter when LU is skipped: it is not even opened."""
    path = tmp_path / "with_bad_lu.zip"
    with zipfile.ZipFile(et1_export) as src, zipfile.ZipFile(path, "w") as dst:
        for info in src.infolist():
            data = b"garbage" if info.filename.endswith("LU_dat.ZIP") else src.read(info)
            dst.writestr(info, data)
    asked: list[str | None] = []

    def include(category: str | None) -> bool:
        asked.append(category)
        return category != "LU"

    rows = _walk(path, tmp_path, include=include)
    assert _keys(rows) == {k for k in ALL if k[0] != "LU"}
    assert "LU" in asked
    with pytest.raises(ArchiveError, match="corrupt"):
        _walk(path, tmp_path / "again")


def test_skip_works_for_folders_too(tmp_path: Path) -> None:
    path = build_et1_archive(tmp_path / "extracted.zip", zipped=False)
    rows = _walk(path, tmp_path, include=lambda c: c not in {"LU", "PhyLDEV"})
    assert {r[0] for r in rows} == {"LDEVEachOfCU", "PhyMPU", "PhyProc"}


# ---- safety --------------------------------------------------------------------------------


def test_zip_slip_in_inner_zip(tmp_path: Path) -> None:
    inner = _zip_bytes({"../../evil.csv": CSV})
    path = _zip(tmp_path / "a.zip", {"out/PhyProc_dat.ZIP": inner})
    with pytest.raises(ArchiveError, match="traversal"):
        _walk(path, tmp_path)
    assert not (tmp_path.parent / "evil.csv").exists()


def test_absolute_path_rejected(tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.zip", {"/etc/PhyProc_dat/x.csv": CSV})
    with pytest.raises(ArchiveError, match="absolute"):
        _walk(path, tmp_path)


def test_symlink_rejected(tmp_path: Path) -> None:
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as zf:
        info = zipfile.ZipInfo("PhyProc_dat/link.csv")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(ArchiveError, match="symlink"):
        _walk(path, tmp_path)


def test_byte_limit_counts_nested_data(tmp_path: Path) -> None:
    """A small zip expanding past the limit (zip bomb) stops the walk."""
    big = b"0," * 200_000  # compresses to almost nothing
    inner = _zip_bytes({"PhyProc_dat/PHY_Short_MP.csv": CSV + big})
    path = _zip(tmp_path / "a.zip", {"out/PhyProc_dat.ZIP": inner})
    with pytest.raises(ArchiveError, match="size exceeds limit"):
        _walk(path, tmp_path, Limits(max_total_bytes=300_000, max_entries=100))


def test_entry_limit(et1_export: Path, tmp_path: Path) -> None:
    with pytest.raises(ArchiveError, match="too many entries"):
        _walk(et1_export, tmp_path, Limits(max_total_bytes=10**8, max_entries=5))


def test_nesting_depth_limit(tmp_path: Path) -> None:
    level = _zip_bytes({"PhyProc_dat/PHY_Short_MP.csv": CSV})
    for i in range(3):
        level = _zip_bytes({f"n{i}.zip": level})
    path = _zip(tmp_path / "a.zip", {"deep.zip": level})
    with pytest.raises(ArchiveError, match="nesting too deep"):
        _walk(path, tmp_path)


def test_corrupt_nested_zip(tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.zip", {"out/PhyProc_dat.ZIP": b"PK\x03\x04 broken"})
    with pytest.raises(ArchiveError, match="corrupt"):
        _walk(path, tmp_path)
