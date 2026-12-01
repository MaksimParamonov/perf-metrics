"""Cache/CLPR objects that are 0 in every metric over the whole history are not listed.

The real exports list every CLPR slot (B85: 384); only the configured ones carry values (B85: 4).
Synthetic archives built in the test: serial 666666, real metric names and ID format, fake values.
"""

import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import _zip_bytes
from tests.test_api import upload

META = b'"Serial Number","Product Name","From","To","Sampling"\n"666666","VSP One B85","","","1"\n'
MINUTES = ["23:57", "23:58", "23:59"]

Files = dict[tuple[str, str], dict[str, list[int]]]


def _csv(day: str, metric: str, values: dict[str, list[int]]) -> bytes:
    lines = [f'"Date","Time","ID","{metric}"']
    for i, t in enumerate(MINUTES):
        lines += [f'"{day}","{t}","{obj}","{vals[i]}"' for obj, vals in values.items()]
    return ("\n".join(lines) + "\n").encode()


def _archive(path: Path, day: str, files: Files) -> Path:
    root = path.stem
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"{root}/export_metadata.zip", _zip_bytes("export_metadata.csv", META))
        for (sub, metric), values in files.items():
            data = _zip_bytes(f"{metric}.csv", _csv(day, metric, values))
            zf.writestr(f"{root}/Cache/{sub}/{metric}.zip", data)
    return path


DAY1: Files = {
    ("CLPR", "Write_Pending_Rate"): {
        "MPU-010/00": [19, 20, 21],
        "MPU-010/01": [0, 0, 0],
        "MPU-020/00": [0, 0, 0],  # active only through Usage_Rate
        "MPU-020/01": [0, 0, -1],  # zeros plus a no-data sentinel: still idle
    },
    ("CLPR", "Usage_Rate"): {
        "MPU-010/00": [60, 61, 62],
        "MPU-010/01": [0, 0, 0],
        "MPU-020/00": [5, 0, 0],
        "MPU-020/01": [0, 0, 0],
    },
    ("CLPR", "Side_File_Rate"): {o: [0, 0, 0] for o in ("MPU-010/00", "MPU-010/01", "MPU-020/00")},
    ("MPUnit", "Write_Pending_Rate"): {"MPU-010": [19, 20, 21], "MPU-110": [0, 0, 0]},
}
DAY2: Files = {("CLPR", "Usage_Rate"): {"MPU-010/01": [0, 7, 0]}}


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        upload(c, _archive(tmp_path / "clpr_day1.zip", "2026/11/10", DAY1))
        c.array_id = c.get("/api/arrays").json()[0]["id"]
        c.tmp = tmp_path
        yield c


def get(client, path: str, **params):
    resp = client.get(f"/api/arrays/{client.array_id}{path}", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def clpr_objects(client, metric: str | None = None) -> list[str]:
    params = {"category": "Cache", "subcategory": "CLPR"}
    if metric:
        params["metric"] = metric
    return [o["object"] for o in get(client, "/objects", **params)["objects"]]


def test_idle_clprs_are_not_listed(client) -> None:
    assert clpr_objects(client) == ["MPU-010/00", "MPU-020/00"]
    assert clpr_objects(client, "Write_Pending_Rate") == ["MPU-010/00", "MPU-020/00"]

    subs = {s["subcategory"]: s["objects"] for s in get(client, "/subcategories", category="Cache")}
    assert subs == {"CLPR": 2, "MPUnit": 2}  # MPUnit is not filtered
    [cache] = [c for c in get(client, "/categories") if c["category"] == "Cache"]
    assert cache["objects"] == 4

    mets = get(client, "/metrics", category="Cache", subcategory="CLPR")
    assert {m["metric"]: m["objects"] for m in mets} == {
        "Side_File_Rate": 2,
        "Usage_Rate": 2,
        "Write_Pending_Rate": 2,
    }


def test_value_sort_skips_idle(client) -> None:
    objs = get(client, "/objects", category="Cache", subcategory="CLPR", metric="Usage_Rate",
               sort="value", stat="max")  # fmt: skip
    assert [(o["object"], o["value"]) for o in objs["objects"]] == [
        ("MPU-010/00", 62.0),
        ("MPU-020/00", 5.0),
    ]


def test_idle_series_still_draws(client) -> None:
    body = get(client, "/series", category="Cache", subcategory="CLPR",
               metric="Write_Pending_Rate", objects="MPU-010/01")  # fmt: skip
    assert [p[1] for p in body["series"][0]["points"]] == [0, 0, 0]


def test_clpr_reappears_when_active_later(client) -> None:
    upload(client, _archive(client.tmp / "clpr_day2.zip", "2026/11/11", DAY2))
    assert clpr_objects(client) == ["MPU-010/00", "MPU-010/01", "MPU-020/00"]
