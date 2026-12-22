"""Shared fixtures: pack the CSV fixture trees into the real nested-zip export layout."""

import io
import os
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
# Real sample archives (git-ignored). PM_EXAMPLES_DIR points elsewhere, e.g. from a worktree.
EXAMPLES = Path(os.environ.get("PM_EXAMPLES_DIR") or Path(__file__).parent.parent / "example")
ET2_EXAMPLES = sorted(EXAMPLES.glob("*.zip")) + sorted((EXAMPLES / "export_tool2").glob("*.zip"))
ET1_EXAMPLES = sorted((EXAMPLES / "export_tool").glob("*.zip"))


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


ET1_FIXTURES = FIXTURES / "et1"
ET1_ROOT = "root/monitor/out"


def build_et1_archive(dest: Path, zipped: bool = True, only: set[str] | None = None) -> Path:
    """Pack tests/fixtures/et1 like a real ET1 export: outer zip → root/monitor/out/ →
    `<Category>_dat.ZIP` (holding `<Category>_dat/*.csv`), except `LDEVEachOfCU_dat/`, a plain
    folder of per-metric zips (`LDEV_IOPS.ZIP` → `LDEV_IOPS/LDEV_IOPS0A.csv`).
    zipped=False writes every container as a plain folder (an export extracted by hand)."""
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
        for cat_dir in sorted(p for p in ET1_FIXTURES.iterdir() if p.is_dir()):
            if only is not None and cat_dir.name[: -len("_dat")] not in only:
                continue
            files = sorted(cat_dir.rglob("*.csv"))
            if not zipped:
                for f in files:
                    out.write(f, f"{ET1_ROOT}/{f.relative_to(ET1_FIXTURES).as_posix()}")
            elif cat_dir.name == "LDEVEachOfCU_dat":
                for group in sorted(p for p in cat_dir.iterdir() if p.is_dir()):
                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, "w") as zf:
                        for f in sorted(group.glob("*.csv")):
                            zf.write(f, f"{group.name}/{f.name}")
                    out.writestr(f"{ET1_ROOT}/{cat_dir.name}/{group.name}.ZIP", buf.getvalue())
            else:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as zf:
                    for f in files:
                        zf.write(f, f"{cat_dir.name}/{f.name}")
                out.writestr(f"{ET1_ROOT}/{cat_dir.name}.ZIP", buf.getvalue())
    return dest


@pytest.fixture
def et1_export(tmp_path: Path) -> Path:
    return build_et1_archive(tmp_path / "out_2026-08-20_net.zip")
