import gzip
import io
import stat
import zipfile
from pathlib import Path

import pytest

from app.ingest.archive import ArchiveError, ExportArchive, Limits, safe_parts, strip_suffixes

BIG = Limits(max_total_bytes=100 * 1024 * 1024, max_entries=1000)


def _members(archive: Path, work: Path, limits: Limits = BIG) -> dict[tuple, bytes]:
    return {m.parts: m.path.read_bytes() for m in ExportArchive(archive, work, limits)}


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_fixture_archive_layout(day1_archive: Path, tmp_path: Path) -> None:
    members = _members(day1_archive, tmp_path / "w")
    assert ("export_metadata",) in members
    assert ("Cache", "CLPR", "Usage_Rate") in members
    assert ("MPU", "Utilization_Rate") in members
    assert members[("MPU", "Utilization_Rate")].startswith(b'"Date","Time","ID"')


def test_temp_files_removed(day1_archive: Path, tmp_path: Path) -> None:
    work = tmp_path / "w"
    for _ in ExportArchive(day1_archive, work, BIG):
        pass
    assert list(work.iterdir()) == []


def test_gzip_and_zip_gz_members(tmp_path: Path) -> None:
    csv = b'"Date","Time","ID","X"\n'
    inner_zip = _zip({"X.csv": csv})
    archive = tmp_path / "a.zip"
    archive.write_bytes(
        _zip(
            {
                "root/A/X.zip.gz": gzip.compress(inner_zip),
                "root/B/Y.gz": gzip.compress(csv),
                "root/C/Z.csv": csv,
            }
        )
    )
    members = _members(archive, tmp_path / "w")
    assert members == {("A", "X"): csv, ("B", "Y"): csv, ("C", "Z"): csv}


@pytest.mark.parametrize("bad", ["../evil.csv", "root/../../evil.csv", "/etc/passwd", "C:/x.csv"])
def test_zip_slip_rejected(tmp_path: Path, bad: str) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({"root/ok.csv": b"x", bad: b"x"}))
    with pytest.raises(ArchiveError):
        _members(archive, tmp_path / "w")


def test_zip_slip_in_nested_zip_rejected(tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({"root/Cat/M.zip": _zip({"../../evil.csv": b"x"})}))
    with pytest.raises(ArchiveError, match="traversal"):
        _members(archive, tmp_path / "w")


def test_symlink_rejected(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("root/link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    archive = tmp_path / "a.zip"
    archive.write_bytes(buf.getvalue())
    with pytest.raises(ArchiveError, match="symlink"):
        _members(archive, tmp_path / "w")


def test_zip_bomb_rejected(tmp_path: Path) -> None:
    bomb = _zip({"M.csv": b"0" * (5 * 1024 * 1024)})  # ~5 KB compressed, 5 MB expanded
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({"root/Cat/M.zip": bomb}))
    assert archive.stat().st_size < 100 * 1024
    with pytest.raises(ArchiveError, match="size"):
        _members(archive, tmp_path / "w", Limits(max_total_bytes=1024 * 1024, max_entries=100))


def test_gzip_bomb_rejected(tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({"root/Cat/M.gz": gzip.compress(b"0" * (5 * 1024 * 1024))}))
    with pytest.raises(ArchiveError, match="size"):
        _members(archive, tmp_path / "w", Limits(max_total_bytes=1024 * 1024, max_entries=100))


def test_too_many_entries(tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({f"root/f{i}.csv": b"x" for i in range(20)}))
    with pytest.raises(ArchiveError, match="entries"):
        _members(archive, tmp_path / "w", Limits(max_total_bytes=10**6, max_entries=10))


def test_nesting_too_deep(tmp_path: Path) -> None:
    deep = _zip({"a.zip": _zip({"b.zip": _zip({"c.csv": b"x"})})})
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({"root/Cat/M.zip": deep}))
    with pytest.raises(ArchiveError, match="deep"):
        _members(archive, tmp_path / "w")


def test_not_a_zip(tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(b"hello")
    with pytest.raises(ArchiveError, match="not a zip"):
        _members(archive, tmp_path / "w")


def test_safe_parts_and_suffixes() -> None:
    assert safe_parts("root\\Cache\\CLPR\\X.zip") == ("root", "Cache", "CLPR", "X.zip")
    assert strip_suffixes("Read_IOPS.zip.gz") == "Read_IOPS"
    assert strip_suffixes("Read_IOPS.CSV") == "Read_IOPS"
