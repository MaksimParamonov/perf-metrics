"""Format detection and the manual override."""

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.config import Settings, get_settings
from app.ingest.archive import ArchiveError, Limits
from app.ingest.detect import (
    MIXED,
    NOT_ET1,
    NOT_ET2,
    FormatError,
    check_format,
    detect,
)
from app.main import create_app
from tests.conftest import FIXTURES
from tests.test_api import upload

LIMITS = Limits(max_total_bytes=10**8, max_entries=1000)
ET1_CSV = FIXTURES / "et1" / "PhyProc_dat" / "PHY_Short_MP.csv"
ET2_CSV = FIXTURES / "export_day1" / "export_day1" / "MPU" / "Utilization_Rate.csv"


def _zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def _inner_zip(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture
def et1_archive(tmp_path: Path) -> Path:
    """Outer zip → out/PhyProc_dat.ZIP → PhyProc_dat/PHY_Short_MP.csv (the real layout)."""
    inner = _inner_zip("PhyProc_dat/PHY_Short_MP.csv", ET1_CSV.read_bytes())
    return _zip(tmp_path / "out_net.zip", {"root/monitor/out/PhyProc_dat.ZIP": inner})


def _detect(path: Path, tmp_path: Path, requested: str = "auto") -> str:
    return detect(path, tmp_path / "work", LIMITS, requested)


# ---- auto: each signal ---------------------------------------------------------------------


def test_et2_by_metadata(day1_archive: Path, tmp_path: Path) -> None:
    assert _detect(day1_archive, tmp_path) == "et2"


def test_et2_by_zip_gz_name(tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.zip", {"exp/MPU/Utilization_Rate.zip.gz": b"x"})
    assert _detect(path, tmp_path) == "et2"


def test_et2_by_long_csv_header(tmp_path: Path) -> None:
    """No metadata and plain .zip names: the first metric file's header decides."""
    inner = _inner_zip("Utilization_Rate.csv", ET2_CSV.read_bytes())
    path = _zip(tmp_path / "a.zip", {"exp/MPU/Utilization_Rate.zip": inner})
    assert _detect(path, tmp_path) == "et2"


def test_et1_by_dat_zip(et1_archive: Path, tmp_path: Path) -> None:
    assert _detect(et1_archive, tmp_path) == "et1"


@pytest.mark.parametrize("name", ["PhyProc_dat/PHY_Short_MP.csv", "x/LDEVEachOfCU_dat/"])
def test_et1_by_dat_folder(name: str, tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.zip", {name: ET1_CSV.read_bytes()})
    assert _detect(path, tmp_path) == "et1"


def test_et1_by_preamble_in_zip(tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.zip", {"PHY_Short_MP.csv": ET1_CSV.read_bytes()})
    assert _detect(path, tmp_path) == "et1"


def test_et1_single_csv(tmp_path: Path) -> None:
    path = tmp_path / "PHY_Short_MP.csv"
    path.write_bytes(ET1_CSV.read_bytes())
    assert _detect(path, tmp_path) == "et1"


def test_et1_single_csv_with_crlf(tmp_path: Path) -> None:
    path = tmp_path / "PHY_Short_MP.csv"
    path.write_bytes(ET1_CSV.read_bytes().replace(b"\n", b"\r\n"))
    assert _detect(path, tmp_path) == "et1"


# ---- auto: mixed, unknown, not an archive ---------------------------------------------------


def test_mixed_fails(tmp_path: Path) -> None:
    path = _zip(
        tmp_path / "a.zip",
        {"exp/export_metadata.zip": b"x", "out/PhyProc_dat.ZIP": b"x"},
    )
    with pytest.raises(FormatError, match="^" + MIXED + "$"):
        _detect(path, tmp_path)


def test_unknown_lists_top_level_entries(tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.zip", {"notes/readme.txt": b"hello", "photo.jpg": b"\xff\xd8"})
    with pytest.raises(FormatError, match=r"^Unknown export format.*notes, photo\.jpg"):
        _detect(path, tmp_path)


def test_garbage_is_not_an_archive(tmp_path: Path) -> None:
    path = tmp_path / "a.zip"
    path.write_bytes(b"this is not a zip")
    with pytest.raises(ArchiveError):
        _detect(path, tmp_path)


def test_unsafe_names_rejected_before_listing(tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.zip", {"../evil.txt": b"x"})
    with pytest.raises(ArchiveError, match="traversal"):
        _detect(path, tmp_path)


# ---- forced format ----------------------------------------------------------------------


def test_forced_matching_format(day1_archive: Path, et1_archive: Path, tmp_path: Path) -> None:
    assert _detect(day1_archive, tmp_path, "et2") == "et2"
    assert _detect(et1_archive, tmp_path, "et1") == "et1"


def test_forced_et1_on_et2_fails(day1_archive: Path, tmp_path: Path) -> None:
    with pytest.raises(FormatError) as exc:
        _detect(day1_archive, tmp_path, "et1")
    assert str(exc.value) == NOT_ET1


def test_forced_et2_on_et1_fails(et1_archive: Path, tmp_path: Path) -> None:
    with pytest.raises(FormatError) as exc:
        _detect(et1_archive, tmp_path, "et2")
    assert str(exc.value) == NOT_ET2


def test_forced_et2_on_single_et1_csv_fails(tmp_path: Path) -> None:
    path = tmp_path / "PHY_Short_MP.csv"
    path.write_bytes(ET1_CSV.read_bytes())
    with pytest.raises(FormatError) as exc:
        _detect(path, tmp_path, "et2")
    assert str(exc.value) == NOT_ET2


def test_forced_format_skips_the_mixed_check(tmp_path: Path) -> None:
    path = _zip(
        tmp_path / "a.zip",
        {"exp/export_metadata.zip": b"x", "out/PhyProc_dat.ZIP": b"x"},
    )
    assert _detect(path, tmp_path, "et1") == "et1"
    assert _detect(path, tmp_path, "et2") == "et2"


@pytest.mark.parametrize(
    ("value", "expected"), [(None, "auto"), ("", "auto"), ("ET1", "et1"), (" et2 ", "et2")]
)
def test_check_format(value: str | None, expected: str) -> None:
    assert check_format(value) == expected


def test_check_format_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="auto, et1, et2"):
        check_format("et3")


# ---- API, upload record and CLI ---------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        yield c


def _only_upload(client: TestClient, body: dict) -> dict:
    return client.get(f"/api/uploads/{body['uploads'][0]['upload_id']}").json()


def test_api_rejects_unknown_format(client: TestClient, day1_archive: Path) -> None:
    files = [("files", (day1_archive.name, day1_archive.read_bytes(), "application/zip"))]
    resp = client.post("/api/uploads", files=files, data={"format": "xml"})
    assert resp.status_code == 400
    assert "auto, et1, et2" in resp.text


def test_api_auto_and_forced_et2(client: TestClient, day1_archive: Path, day2_archive) -> None:
    done = _only_upload(client, upload(client, day1_archive))
    assert (done["status"], done["source"]) == ("done", "et2")
    forced = _only_upload(client, upload(client, day2_archive, format="et2"))
    assert (forced["status"], forced["source"]) == ("done", "et2")


def test_api_forced_mismatch_fails(client: TestClient, day1_archive: Path) -> None:
    failed = _only_upload(client, upload(client, day1_archive, format="et1"))
    assert failed["status"] == "failed"
    assert failed["error"] == NOT_ET1
    assert client.get("/api/arrays").json() == []


def test_api_imports_et1(client: TestClient, et1_archive: Path) -> None:
    done = _only_upload(client, upload(client, et1_archive))
    assert (done["status"], done["source"], done["interval_sec"]) == ("done", "et1", 60)
    assert [a["serial"] for a in client.get("/api/arrays").json()] == ["12345"]


def test_upload_page_offers_format(client: TestClient) -> None:
    page = client.get("/upload").text
    assert 'name="format"' in page
    for value in ("auto", "et1", "et2"):
        assert f'value="{value}"' in page


def test_requested_format_survives_restart(tmp_path: Path, day1_archive: Path) -> None:
    """A queued upload keeps its forced format across a restart (kept in uploads.source)."""
    settings = Settings(data_dir=tmp_path / "data")
    with TestClient(create_app(settings)) as c:
        service = c.app.state.uploads
        service.stop()  # nothing is processed: the upload stays queued
        with day1_archive.open("rb") as fh:
            body = service.submit([(day1_archive.name, fh)], fmt="et1")
        uid = body["uploads"][0]["upload_id"]
        assert c.get(f"/api/uploads/{uid}").json()["source"] == "et1"
    with TestClient(create_app(settings)) as c:
        c.app.state.uploads.wait_idle()
        row = c.get(f"/api/uploads/{uid}").json()
    assert (row["status"], row["error"]) == ("failed", NOT_ET1)


@pytest.fixture
def cli_data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PM_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_cli_format_option(cli_data_dir, day1_archive: Path, capsys) -> None:
    assert cli.main(["import", "--format", "et1", str(day1_archive)]) == 1
    assert NOT_ET1 in capsys.readouterr().out
    assert cli.main(["import", "--format", "et2", str(day1_archive)]) == 0


def test_cli_rejects_unknown_format(cli_data_dir, day1_archive: Path) -> None:
    with pytest.raises(SystemExit):
        cli.main(["import", "--format", "xml", str(day1_archive)])
