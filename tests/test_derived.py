"""Derived Port Block_Size = Total_Transfer_Rate / Total_IOPS, computed at query time.
Fixture values: tests/fixtures/README.md (export_blocksize)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.test_api import upload

BS = {"category": "Port", "subcategory": "Target", "metric": "Block_Size"}


@pytest.fixture
def client(tmp_path: Path, make_archive):
    archive = make_archive("export_blocksize", "bs.zip")
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        upload(c, archive)
        c.array_id = c.get("/api/arrays").json()[0]["id"]
        yield c


def get(client, path: str, **params):
    resp = client.get(f"/api/arrays/{client.array_id}{path}", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_listed_in_every_port_subcategory(client) -> None:
    for sub, objects in (("Target", 2), ("Initiator", 1)):
        mets = {m["metric"]: m for m in get(client, "/metrics", category="Port", subcategory=sub)}
        assert mets["Block_Size"] == {
            "metric": "Block_Size", "unit": "KB", "objects": objects, "derived": True,
            "visible": True,
        }  # fmt: skip
        assert mets["Total_IOPS"]["derived"] is False


def test_objects_need_both_sources(client) -> None:
    objs = get(client, "/objects", **BS, sort="name")
    assert [o["object"] for o in objs["objects"]] == ["CL1-A", "CL2-B"]  # CL3-A has no IOPS
    # avg over the range = total transfer / total IOPS: 11000 / 300 for CL1-A.
    values = {o["object"]: o["value"] for o in objs["objects"]}
    assert values == {"CL1-A": pytest.approx(36.667), "CL2-B": 100}
    peak = get(client, "/objects", **BS, sort="value", stat="max")
    assert [(o["object"], o["value"]) for o in peak["objects"]] == [("CL2-B", 100), ("CL1-A", 40)]


def test_series_raw_and_null_when_iops_zero(client) -> None:
    body = get(client, "/series", **BS, objects="CL1-A|CL2-B")
    assert body["unit"] == "KB" and body["bucket_sec"] == 60
    cl1a, cl2b = (s["points"] for s in body["series"])
    assert [p[1] for p in cl1a] == [40, 30, None, None]  # IOPS 0 → null
    assert [p[1] for p in cl2b] == [100] * 4


def test_series_downsampled_from_bucket_sums(client) -> None:
    body = get(client, "/series", **BS, objects="CL1-A", max_points=2)
    assert body["bucket_sec"] == 120
    # Buckets 23:56 (4000/100), 23:58 ((6000+1000)/(200+0) = 35, not the mean of ratios 30),
    # 00:00 (0/0 → null).
    assert body["series"][0]["points"] == [
        ["2026-11-10T23:56:00", 40],
        ["2026-11-10T23:58:00", 35],
        ["2026-11-11T00:00:00", None],
    ]


def test_visibility_covers_derived(client) -> None:
    rows = client.get("/api/metric-visibility", params={"category": "Port"}).json()
    block = {r["subcategory"]: r["visible"] for r in rows if r["metric"] == "Block_Size"}
    assert block == {"Target": True, "Initiator": True}  # listed in config/metrics.yaml
