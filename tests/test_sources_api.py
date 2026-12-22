"""API `source` parameter and the `et1:` section of the metric visibility config."""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.visibility import parse_config
from tests.test_api import upload


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        yield c


@pytest.fixture
def both(client: TestClient, make_archive, et1_export: Path) -> int:
    """One array (serial 12345) with ET2 and ET1 data."""
    upload(client, make_archive(serial="12345"), et1_export)
    (arr,) = client.get("/api/arrays").json()
    return arr["id"]


def _get(client: TestClient, path: str, **params):
    resp = client.get(path, params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_array_lists_sources(client: TestClient, both: int) -> None:
    assert _get(client, f"/api/arrays/{both}")["sources"] == ["et2", "et1"]


def test_only_et1_array(client: TestClient, et1_export: Path) -> None:
    upload(client, et1_export)
    (arr,) = client.get("/api/arrays").json()
    assert _get(client, f"/api/arrays/{arr['id']}")["sources"] == ["et1"]
    assert _get(client, f"/api/arrays/{arr['id']}/categories") == []  # default et2


def test_categories_per_source(client: TestClient, both: int) -> None:
    et2 = {c["category"] for c in _get(client, f"/api/arrays/{both}/categories")}
    et1 = {c["category"] for c in _get(client, f"/api/arrays/{both}/categories", source="et1")}
    assert "Cache" in et2 and "Cache" not in et1
    assert et1 == {"LDEVEachOfCU", "PhyMPU", "PhyProc"}  # default skip list applied


def test_invalid_source_rejected(client: TestClient, both: int) -> None:
    resp = client.get(f"/api/arrays/{both}/categories", params={"source": "et3"})
    assert resp.status_code == 422


def test_metrics_objects_series_et1(client: TestClient, both: int) -> None:
    base = f"/api/arrays/{both}"
    metrics = _get(client, f"{base}/metrics", category="PhyMPU", source="et1")
    by_name = {m["metric"]: m for m in metrics}
    assert by_name["PHY_Short_Cache_Usage_Rate"]["visible"] is True  # from the et1: section
    assert by_name["PHY_Short_Cache_Usage_Rate"]["unit"] == "%"
    objs = _get(
        client, f"{base}/objects", category="PhyMPU", metric="PHY_Short_Cache_Usage_Rate",
        source="et1",
    )["objects"]  # fmt: skip
    assert [o["object"] for o in objs] == ["ALL", "MPU-010/00(CLPR0)", "MPU-010/01(CLPR1)"]
    body = _get(
        client, f"{base}/series", category="PhyMPU", metric="PHY_Short_Cache_Usage_Rate",
        objects="ALL|MPU-010/00(CLPR0)", source="et1",
        **{"from": "2026-08-19T13:00:00", "to": "2026-08-19T14:00:00"},
    )  # fmt: skip
    assert body["source"] == "et1" and body["unit"] == "%" and body["threshold"] is None
    assert [v for _, v in body["series"][0]["points"] if v is not None] == [76, 77, 77, 76]


def test_et2_requests_unchanged(client: TestClient, both: int) -> None:
    """Old clients (no source) still get exactly the ET2 data."""
    base = f"/api/arrays/{both}"
    a = _get(client, f"{base}/metrics", category="Cache", subcategory="CLPR")
    b = _get(client, f"{base}/metrics", category="Cache", subcategory="CLPR", source="et2")
    assert a == b and a


# ---- visibility config ----------------------------------------------------------------------


def test_parse_et1_section() -> None:
    cfg = parse_config(
        "Cache:\n  visible: [Usage_Rate]\net1:\n  PhyMPU:\n    visible: [PHY_Short_MP]\n"
    )
    assert cfg.default("Cache", "CLPR", "Usage_Rate")
    assert not cfg.default("PhyMPU", "", "PHY_Short_MP")  # not an ET2 rule
    assert cfg.for_source("et1").default("PhyMPU", "", "PHY_Short_MP")
    assert cfg.warnings == []


def test_parse_bad_et1_section() -> None:
    cfg = parse_config("et1: [oops]\n")
    assert cfg.warnings and "et1" in cfg.warnings[0]
    assert cfg.for_source("et1").categories == {}


def test_visibility_api_per_format(client: TestClient, both: int) -> None:
    rows = _get(client, "/api/metric-visibility", category="PhyMPU", format="et1")
    assert {r["metric"] for r in rows} >= {"PHY_Short_Cache_Usage_Rate"}
    resp = client.put(
        "/api/metric-visibility",
        params={"format": "et1"},
        json=[{"category": "PhyMPU", "metric": "PHY_Short_Cache_Usage_Rate", "visible": False}],
    )
    assert resp.status_code == 200
    m = {
        x["metric"]: x["visible"]
        for x in _get(client, f"/api/arrays/{both}/metrics", category="PhyMPU", source="et1")
    }
    assert m["PHY_Short_Cache_Usage_Rate"] is False
    # The ET2 side is untouched, and an ET2 reset leaves the ET1 override.
    assert client.post("/api/metric-visibility/reset", json={}).json() == {"removed": 0}
    removed = client.post("/api/metric-visibility/reset", json={"format": "et1"}).json()
    assert removed == {"removed": 1}


def test_export_has_et1_section(client: TestClient, both: int) -> None:
    text = client.get("/api/metric-visibility/export.yaml").text
    data = yaml.safe_load(text)
    assert "Cache" in data and "et1" in data
    assert "PHY_Short_Cache_Usage_Rate" in data["et1"]["PhyMPU"]["visible"]
    # Round trip: the export, used as the file, gives the same ET1 visibility.
    cfg = parse_config(text)
    assert cfg.for_source("et1").default("PhyMPU", "", "PHY_Short_Cache_Usage_Rate")
