"""Per-category import filter: ET1 skip list, unsupported
PhyProcDetail, per-upload "Include LU"."""

import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.config import Settings, get_settings, parse_categories
from app.db.connection import Database
from app.ingest.archive import Limits
from app.ingest.loader import IngestOptions, ingest_archive
from app.main import create_app
from tests.test_api import upload

LIMITS = Limits(max_total_bytes=10**8, max_entries=1000)
DEFAULT_SKIP = frozenset({"LU", "PhyLDEV", "PhyProcDetail", "RCLU", "URLU", "RCLDEV", "URLDEV"})
DETAIL = (
    'PHY_MPU_MPU-010.MP010-00.csv\n"Serial number : 12345(VSP 5200, 5600, 5200H, 5600H)"\n'
    "From : 2026/08/19 08:34\nTo   : 2026/08/20 08:34\nsampling rate : 1\n\n"
    '"No.","time","1","2"\n'
    '"1","2026/08/19 08:35",Open-Target;LDEV;00:20:38;2,System;LDEV;00:20:3b;2\n'
)


def _ingest(db: Database, path: Path, tmp_path: Path, **kw):
    kw.setdefault("et1_skip_categories", DEFAULT_SKIP)
    return ingest_archive(db, path, tmp_path / "work", IngestOptions(limits=LIMITS, **kw))


def _categories(db: Database) -> set[str]:
    with db.read() as cur:
        return {r[0] for r in cur.execute("SELECT DISTINCT category FROM series").fetchall()}


def _with_entry(src: Path, dest: Path, name: str, data: bytes) -> Path:
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dest, "w") as b:
        for info in a.infolist():
            b.writestr(info, a.read(info))
        b.writestr(name, data)
    return dest


def test_default_setting() -> None:
    assert Settings().et1_skipped_categories == DEFAULT_SKIP
    assert parse_categories(" LU, ,PG ") == {"LU", "PG"}
    assert parse_categories(None) == frozenset()


def test_default_skips_lu_and_phyldev(et1_export: Path, tmp_path: Path) -> None:
    db = Database(":memory:")
    res = _ingest(db, et1_export, tmp_path)
    assert _categories(db) == {"LDEVEachOfCU", "PhyMPU", "PhyProc"}
    notes = [w for p, w in res.warnings if p == ""]
    assert "categories skipped by configuration: LU, PhyLDEV" in notes


def test_include_lu_for_one_upload(et1_export: Path, tmp_path: Path) -> None:
    db = Database(":memory:")
    _ingest(db, et1_export, tmp_path, include_categories=frozenset({"LU"}))
    assert "LU" in _categories(db) and "PhyLDEV" not in _categories(db)


def test_skipped_zip_is_not_unpacked(et1_export: Path, tmp_path: Path) -> None:
    """A broken URLU_dat.ZIP does not fail the upload: skipped categories are never opened."""
    path = _with_entry(et1_export, tmp_path / "b.zip", "root/monitor/out/URLU_dat.ZIP", b"junk")
    db = Database(":memory:")
    res = _ingest(db, path, tmp_path)
    assert res.points > 0
    assert any("URLU" in w for _, w in res.warnings)


def test_phyprocdetail_is_never_imported(et1_export: Path, tmp_path: Path) -> None:
    detail = _zip_bytes("PhyProcDetail_dat/PHY_MPU_MPU-010.MP010-00.csv", DETAIL.encode())
    path = _with_entry(
        et1_export, tmp_path / "d.zip", "root/monitor/out/PhyProcDetail_dat.ZIP", detail
    )
    db = Database(":memory:")
    res = _ingest(
        db, path, tmp_path, et1_skip_categories=frozenset(), include_categories={"PhyProcDetail"}
    )
    assert "PhyProcDetail" not in _categories(db)
    assert ("", "category 'PhyProcDetail' is not importable (text cells, not values); skipped") in (
        res.warnings
    )
    assert res.skipped_invalid == 0  # its text cells were never parsed


def test_include_applies_to_et2_lu(day1_archive: Path, tmp_path: Path) -> None:
    db = Database(":memory:")
    _ingest(
        db,
        day1_archive,
        tmp_path,
        skip_categories=frozenset({"LU"}),
        include_categories=frozenset({"LU"}),
    )
    assert "LU" in _categories(db)


def _zip_bytes(name: str, data: bytes) -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, data)
    return buf.getvalue()


# ---- API, form, restart, CLI ---------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        yield c


def _series_categories(client: TestClient) -> set[str]:
    with client.app.state.db.read() as cur:
        return {r[0] for r in cur.execute("SELECT DISTINCT category FROM series").fetchall()}


def test_api_default_and_include(client: TestClient, et1_export: Path, tmp_path: Path) -> None:
    body = upload(client, et1_export)
    row = client.get(f"/api/uploads/{body['uploads'][0]['upload_id']}").json()
    assert row["include_categories"] is None
    assert "LU" not in _series_categories(client)

    again = build_copy(et1_export, tmp_path)  # another file (new hash), same data
    body = upload(client, again, include="LU")
    row = client.get(f"/api/uploads/{body['uploads'][0]['upload_id']}").json()
    assert (row["status"], row["include_categories"]) == ("done", "LU")
    assert "LU" in _series_categories(client)


def build_copy(path: Path, tmp_path: Path) -> Path:
    dest = tmp_path / f"copy_{path.name}"
    return _with_entry(path, dest, "root/monitor/out/notes.txt", b"other hash")


def test_upload_page_has_include_lu(client: TestClient) -> None:
    assert 'id="include-lu"' in client.get("/upload").text


def test_include_survives_restart(tmp_path: Path, et1_export: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    with TestClient(create_app(settings)) as c:
        service = c.app.state.uploads
        service.stop()
        with et1_export.open("rb") as fh:
            uid = service.submit([(et1_export.name, fh)], include=frozenset({"LU"}))["uploads"][0][
                "upload_id"
            ]
    with TestClient(create_app(settings)) as c:
        c.app.state.uploads.wait_idle()
        assert c.get(f"/api/uploads/{uid}").json()["status"] == "done"
        assert "LU" in _series_categories(c)


@pytest.fixture
def cli_data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PM_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    yield tmp_path / "data"
    get_settings.cache_clear()


def test_cli_include(cli_data_dir: Path, et1_export: Path) -> None:
    assert cli.main(["import", "--include", "LU", str(et1_export)]) == 0
    db = Database(cli_data_dir / "metrics.duckdb")
    try:
        assert "LU" in _categories(db)
    finally:
        db.close()


def test_env_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PM_ET1_SKIP_CATEGORIES", "PhyLDEV")
    assert Settings().et1_skipped_categories == {"PhyLDEV"}
