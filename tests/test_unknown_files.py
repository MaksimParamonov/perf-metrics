"""Unknown and unreadable members: unknown categories still load by the generic rule,
everything else that is not a metric file is skipped; each case is reported as an upload warning."""

import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.connection import Database
from app.ingest.archive import Limits
from app.ingest.loader import IngestOptions, ingest_archive
from app.main import create_app
from tests.conftest import _zip_bytes
from tests.test_api import upload

META = b'"Serial Number","Product Name","From","To","Sampling"\n"555555","VSP One B85","","","1"\n'
GOOD = '"Date","Time","ID","{m}"\n"2026/11/10","23:57","X-1","5"\n"2026/11/10","23:58","X-1","6"\n'


@pytest.fixture
def odd_archive(tmp_path: Path) -> Path:
    """Real layout plus an unknown category, a text file, a broken CSV, a stray and a deep file."""
    members = {
        "export_metadata.zip": _zip_bytes("export_metadata.csv", META),
        "Cache/CLPR/Usage_Rate.zip": _zip_bytes(
            "Usage_Rate.csv", GOOD.format(m="Usage_Rate").encode()
        ),
        "NewCategory/Sub/Foo_IOPS.zip": _zip_bytes(
            "Foo_IOPS.csv", GOOD.format(m="Foo_IOPS").encode()
        ),
        "Port/readme.txt": b"notes about this export",
        "Cache/CLPR/Broken.zip": _zip_bytes("Broken.csv", b'"Time","ID"\n"23:57","x"\n'),
        "notes.txt": b"stray file at the root",
        "Port/Target/extra/Deep_IOPS.zip": _zip_bytes(
            "Deep_IOPS.csv", GOOD.format(m="Deep_IOPS").encode()
        ),
    }
    path = tmp_path / "odd.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(f"b85_export_data_9/{name}", data)
    return path


def test_loader_warnings(odd_archive: Path, tmp_path: Path) -> None:
    db = Database(":memory:")
    opts = IngestOptions(limits=Limits(10**8, 1000), skip_categories=frozenset())
    res = ingest_archive(db, odd_archive, tmp_path / "work", opts)
    warnings = {(Path(src).name if src else "", msg) for src, msg in res.warnings}

    assert ("", "unknown category 'NewCategory': loaded with the generic rule") in warnings
    assert ("readme.txt", "not a metric file (.txt), skipped") in warnings
    assert any(src == "Broken.csv" and "unreadable file skipped" in m for src, m in warnings)
    assert ("notes.txt", "unexpected path, skipped") in warnings
    assert ("Deep_IOPS.csv", "unexpected path, skipped") in warnings

    with db.read() as cur:
        loaded = cur.execute(
            "SELECT DISTINCT category, subcategory, metric FROM series ORDER BY ALL"
        ).fetchall()
    # The unknown category is loaded; nothing else besides the normal file.
    assert loaded == [("Cache", "CLPR", "Usage_Rate"), ("NewCategory", "Sub", "Foo_IOPS")]
    assert res.points == 4


def test_upload_detail_shows_warnings(odd_archive: Path, tmp_path: Path) -> None:
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        upload(c, odd_archive)
        [u] = c.get("/api/uploads").json()
        assert u["status"] == "done"
        detail = c.get(f"/api/uploads/{u['upload_id']}").json()
        messages = [w["message"] for w in detail["warnings"]]
        assert "unknown category 'NewCategory': loaded with the generic rule" in messages
        assert "not a metric file (.txt), skipped" in messages
        cats = [x["category"] for x in c.get(f"/api/arrays/{u['array_id']}/categories").json()]
        assert cats == ["Cache", "NewCategory"]
