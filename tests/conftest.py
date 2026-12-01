"""Shared fixtures: pack the CSV fixture trees into the real nested-zip export layout."""

import io
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
EXAMPLES = Path(__file__).parent.parent / "example"


def _zip_bytes(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, data)
    return buf.getvalue()


def build_archive(
    src: Path, dest: Path, serial: str | None = None, transform: Callable | None = None
) -> Path:
    """Pack a fixture tree (<src>/<root>/...csv) like a real export: each CSV becomes
    <Metric>.zip holding <Metric>.csv, all inside one outer zip."""
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
        for f in sorted(src.rglob("*.csv")):
            rel = f.relative_to(src).as_posix()
            data = f.read_bytes()
            if serial and f.name == "export_metadata.csv":
                data = data.replace(b'"123456"', f'"{serial}"'.encode())
            if transform:
                data = transform(rel, data)
            out.writestr(rel[: -len(".csv")] + ".zip", _zip_bytes(f.name, data))
    return dest


@pytest.fixture
def day1_archive(tmp_path: Path) -> Path:
    return build_archive(FIXTURES / "export_day1", tmp_path / "b85_export_data_1.zip")


@pytest.fixture
def day2_archive(tmp_path: Path) -> Path:
    return build_archive(FIXTURES / "export_day2", tmp_path / "b85_export_data_2.zip")


@pytest.fixture
def make_archive(tmp_path: Path) -> Callable[..., Path]:
    def _make(fixture: str = "export_day1", name: str = "a.zip", **kw) -> Path:
        return build_archive(FIXTURES / fixture, tmp_path / name, **kw)

    return _make


@pytest.fixture(autouse=True)
def _no_auto_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fixture data is dated 2026-11; the startup cleanup would remove it as too old."""
    monkeypatch.setenv("PM_CLEANUP_INTERVAL_HOURS", "0")
