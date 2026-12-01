from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.query import choose_bucket
from tests.test_api import upload


@pytest.fixture
def client(tmp_path: Path, day1_archive: Path, day2_archive: Path):
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        upload(c, day1_archive, day2_archive)
        c.array_id = c.get("/api/arrays").json()[0]["id"]
        yield c


def get(client, path: str, **params):
    resp = client.get(f"/api/arrays/{client.array_id}{path}", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def names(objs: dict) -> list[str]:
    return [o["object"] for o in objs["objects"]]


def test_array_detail(client) -> None:
    arr = get(client, "")
    assert arr["serial"] == "123456"
    assert arr["interval_sec"] == 60
    assert arr["data_from"] == "2026-11-10T23:57:00"
    assert arr["data_to"] == "2026-11-11T00:04:00"
    assert client.get("/api/arrays/999").status_code == 404


def test_tree_levels(client) -> None:
    cats = {c["category"]: c for c in get(client, "/categories")}
    assert set(cats) == {"Cache", "LDEV", "MPU", "Port"}
    assert cats["Cache"]["has_subcategories"] is True
    assert cats["MPU"]["has_subcategories"] is False

    subs = [s["subcategory"] for s in get(client, "/subcategories", category="Cache")]
    assert subs == ["CLPR", "MPUnit", "StorageSystem"]
    assert [s["subcategory"] for s in get(client, "/subcategories", category="MPU")] == [""]

    mets = get(client, "/metrics", category="LDEV", subcategory="DP")
    assert {m["metric"]: m["unit"] for m in mets} == {
        "Read_IOPS": "IOPS",
        "Read_Response_Time": "ms",
    }

    objs = get(client, "/objects", category="LDEV", subcategory="DP", metric="Read_IOPS")
    assert objs["total"] == 3
    assert names(objs) == ["00:00:01", "00:00:0A", "00:01:FF"]
    objs = get(client, "/objects", category="LDEV", subcategory="DP", q="0a")
    assert names(objs) == ["00:00:0A"]


def test_series_full_range(client) -> None:
    body = get(
        client,
        "/series",
        category="Cache",
        subcategory="StorageSystem",
        metric="Write_Pending_Rate",
        objects="Storage System",
    )
    assert body["bucket_sec"] == 60 and body["unit"] == "%"
    [s] = body["series"]
    ts = [p[0] for p in s["points"]]
    assert ts[0] == "2026-11-10T23:57:00" and ts[-1] == "2026-11-11T00:04:00"
    assert len(ts) == 8  # continuous across midnight and the two uploads
    assert all(p[1] is not None for p in s["points"])


def test_series_range_and_multiple_objects(client) -> None:
    body = get(
        client,
        "/series",
        category="LDEV",
        subcategory="DP",
        metric="Read_Response_Time",
        objects="00:00:01|00:01:FF|nope",
        **{"from": "2026-11-11T00:00:00", "to": "2026-11-11T00:01:00"},
    )
    by_obj = {s["object"]: s["points"] for s in body["series"]}
    assert len(by_obj["00:00:01"]) == 2
    assert by_obj["00:01:FF"] == []  # sentinel-only: no data
    assert by_obj["nope"] == []


def test_series_downsampling_and_agg(client) -> None:
    params = dict(category="MPU", metric="Utilization_Rate", objects="MPU-010", max_points=2)
    avg = get(client, "/series", **params)
    mx = get(client, "/series", agg="max", **params)
    assert avg["bucket_sec"] == 300
    assert len(avg["series"][0]["points"]) <= 3
    assert all(
        a[1] <= m[1]
        for a, m in zip(avg["series"][0]["points"], mx["series"][0]["points"], strict=True)
    )


def test_series_bad_requests(client) -> None:
    base = f"/api/arrays/{client.array_id}/series"
    q = dict(category="MPU", metric="Utilization_Rate", objects="MPU-010")
    assert client.get(base, params={**q, "agg": "median"}).status_code == 400
    assert (
        client.get(
            base, params={**q, "from": "2026-11-12T00:00:00", "to": "2026-11-11T00:00:00"}
        ).status_code
        == 400
    )


def test_choose_bucket() -> None:
    d0 = datetime(2026, 1, 1)
    assert choose_bucket(60, d0, datetime(2026, 1, 2), 2000) == 60
    assert choose_bucket(60, d0, datetime(2026, 1, 8), 2000) == 600
    assert choose_bucket(300, d0, datetime(2026, 1, 2), 2000) == 300
    assert choose_bucket(60, d0, datetime(2027, 1, 1), 2000) == 21600


def test_top_n_via_value_sort(client) -> None:
    """Top N = objects sorted by value desc, first N (the picker's "Select top N")."""
    q = dict(category="LDEV", subcategory="DP", metric="Read_IOPS", sort="value")
    top = get(client, "/objects", limit=2, **q)
    # Fixture: 00:01:FF is always 0; 00:0A is 00:01 + 100.
    assert names(top) == ["00:00:0A", "00:00:01"]
    assert top["objects"][0]["value"] > top["objects"][1]["value"]
    assert names(get(client, "/objects", limit=1, stat="max", **q)) == ["00:00:0A"]
    window = get(client, "/objects", limit=5, **q,
                 **{"from": "2026-11-11T00:03:00", "to": "2026-11-11T00:04:00"})  # fmt: skip
    assert window["total"] == 3
    resp = client.get(f"/api/arrays/{client.array_id}/objects", params={**q, "stat": "median"})
    assert resp.status_code == 400


def test_series_converts_response_time_to_ms(client) -> None:
    body = get(
        client,
        "/series",
        category="LDEV",
        subcategory="DP",
        metric="Read_Response_Time",
        objects="00:00:01",
        to="2026-11-10T23:58:00",
    )
    assert body["unit"] == "ms"
    # Source CSV: 450 and 453 µs.
    assert [p[1] for p in body["series"][0]["points"]] == [0.45, 0.453]


def test_mixed_panel_units_are_distinct(client) -> None:
    """A panel mixing Cache % and Port KB/s gets one unit per series group (left/right axis)."""
    common = {"to": "2026-11-10T23:58:00"}
    wp = get(client, "/series", category="Cache", subcategory="StorageSystem",
             metric="Write_Pending_Rate", objects="Storage System", **common)  # fmt: skip
    tr = get(client, "/series", category="Port", subcategory="Target",
             metric="Total_Transfer_Rate", objects="CL1-A", **common)  # fmt: skip
    assert (wp["unit"], tr["unit"]) == ("%", "KB/s")


def test_objects_paging(client) -> None:
    """Limit/offset page through matches; total always counts all of them."""
    params = {"category": "LDEV", "subcategory": "DP", "metric": "Read_IOPS", "limit": 2}
    page1 = get(client, "/objects", **params)
    page2 = get(client, "/objects", **params, offset=2)
    assert page1["total"] == page2["total"] == 3
    assert names(page1) + names(page2) == ["00:00:01", "00:00:0A", "00:01:FF"]
    assert get(client, "/objects", **params, offset=10) == {"total": 3, "objects": []}
    assert get(client, "/objects", **params, q="1")["total"] == 2  # 00:00:01, 00:01:FF


def test_objects_sort_by_value(client) -> None:
    """Value sort is descending by default; the value is shown for every object."""
    params = {"category": "LDEV", "subcategory": "DP", "metric": "Read_IOPS"}
    peak = get(client, "/objects", **params, sort="value", stat="max")
    assert [(o["object"], o["value"]) for o in peak["objects"]] == [
        ("00:00:0A", 528),
        ("00:00:01", 428),
        ("00:01:FF", 0),
    ]
    asc = get(client, "/objects", **params, sort="value", stat="max", order="asc")
    assert names(asc) == ["00:01:FF", "00:00:01", "00:00:0A"]
    avg = get(client, "/objects", **params, sort="value", limit=1)
    assert avg["total"] == 3 and names(avg) == ["00:00:0A"]
    # Name sort still reports values (avg over the range) for the page.
    by_name = get(client, "/objects", **params, limit=2)
    assert names(by_name) == ["00:00:01", "00:00:0A"]
    assert all(o["value"] is not None for o in by_name["objects"])
    # The range narrows the values: only 23:57 (day 1 first minute).
    one = get(client, "/objects", **params, sort="value", stat="max",
              **{"from": "2026-11-10T23:57:00", "to": "2026-11-10T23:57:00"})  # fmt: skip
    assert peak["objects"][0]["value"] >= one["objects"][0]["value"]


def test_objects_bad_sort(client) -> None:
    params = {"category": "LDEV", "subcategory": "DP", "sort": "value"}
    resp = client.get(f"/api/arrays/{client.array_id}/objects", params=params)
    assert resp.status_code == 400
