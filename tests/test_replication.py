"""TrueCopy / UR with synthetic data (real metric names, placeholder IDs and values).

Both real B85 exports have these files header-only; not verified on real data yet.
Fixture: tests/fixtures/export_replication (see tests/fixtures/README.md).
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.test_api import upload

TRUECOPY_UNITS = {
    "Differential_Track": "count",
    "Initial_Copy_Data_Transfer_Rate": "KB/s",
    "Initial_Copy_RIOPS": "IOPS",
    "Initial_Copy_Response_Time": "ms",
    "Pair_Synchronous_Rate": "%",
    "RIO_Error_Count": "count",
    "Total_RIOPS": "IOPS",
    "Update_Copy_Data_Transfer_Rate": "KB/s",
    "Update_Copy_RIOPS": "IOPS",
    "Update_Copy_Response_Time": "ms",
    "Write_RIOPS": "IOPS",
}


@pytest.fixture
def client(tmp_path: Path, make_archive):
    archive = make_archive("export_replication", "repl.zip")
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        upload(c, archive)
        c.array_id = c.get("/api/arrays").json()[0]["id"]
        yield c


def get(client, path: str, **params):
    resp = client.get(f"/api/arrays/{client.array_id}{path}", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_truecopy_tree_and_units(client) -> None:
    cats = {c["category"]: c for c in get(client, "/categories")}
    assert cats["TrueCopy"]["has_subcategories"]
    subs = [s["subcategory"] for s in get(client, "/subcategories", category="TrueCopy")]
    # TrueCopy/LU is loaded: only the top-level LU category is skipped.
    assert subs == ["LDEV", "LU", "StorageSystem"]
    for sub in subs:
        mets = get(client, "/metrics", category="TrueCopy", subcategory=sub)
        assert {m["metric"]: m["unit"] for m in mets} == TRUECOPY_UNITS


def test_truecopy_values(client) -> None:
    body = get(client, "/series", category="TrueCopy", subcategory="LDEV",
               metric="Update_Copy_Response_Time", objects="00:00:01|00:00:02")  # fmt: skip
    a, b = (s["points"] for s in body["series"])
    assert [p[1] for p in a] == [0.8, 0.81, 0.82]  # µs → ms
    assert [p[1] for p in b] == [0.9, 0.91]  # the -1 sentinel at 23:59 is dropped


UR_UNITS = {
    "Initial_Copy_Hit_Rate": "%",
    "Initial_Copy_Transfer_Rate": "KB/s",
    "Master_JNL_Data_Usage_Rate": "%",
    "Master_JNL_Journal_Count": "count",
    "Master_JNL_Meta_Data_Usage_Rate": "%",
    "Master_JNL_RIOPS": "IOPS",
    "Master_JNL_RIO_Response_Time": "ms",
    "Master_JNL_Transfer_Rate": "KB/s",
    "Remote_JNL_Data_Usage_Rate": "%",
    "Remote_JNL_Journal_Count": "count",
    "Remote_JNL_Meta_Data_Usage_Rate": "%",
    "Remote_JNL_RIOPS": "IOPS",
    "Remote_JNL_RIO_Response_Time": "ms",
    "Remote_JNL_Transfer_Rate": "KB/s",
    "Write_IOPS": "IOPS",
    "Write_Transfer_Rate": "KB/s",
}


def test_ur_tree_and_units(client) -> None:
    subs = {s["subcategory"]: s for s in get(client, "/subcategories", category="UR")}
    assert set(subs) == {"Journal", "LDEV", "LU", "StorageSystem"}
    # Metric sets differ per subcategory.
    counts = {s: v["metrics"] for s, v in subs.items()}
    assert counts == {"Journal": 16, "LDEV": 4, "LU": 4, "StorageSystem": 12}
    for sub in subs:
        mets = get(client, "/metrics", category="UR", subcategory=sub)
        for m in mets:
            assert m["unit"] == UR_UNITS[m["metric"]], (sub, m)


def test_ur_values(client) -> None:
    body = get(client, "/series", category="UR", subcategory="Journal",
               metric="Master_JNL_Data_Usage_Rate", objects="000")  # fmt: skip
    assert body["unit"] == "%"
    assert [p[1] for p in body["series"][0]["points"]] == [40, 41, 42]
