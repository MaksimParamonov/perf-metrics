"""Port link speeds and the bandwidth line on Port transfer-rate charts.

Fixture: tests/fixtures/export_blocksize (ports CL1-A, CL2-B, CL3-A in Port/Target and Initiator).
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.test_api import upload

PORTS = "CL1-A|CL2-B|CL3-A"


@pytest.fixture
def client(tmp_path: Path, make_archive):
    archive = make_archive("export_blocksize", "bs.zip")
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        upload(c, archive)
        c.api = f"/api/arrays/{c.get('/api/arrays').json()[0]['id']}"
        yield c


def links(client, metric: str = "Total_Transfer_Rate") -> dict[str, dict]:
    params = {"category": "Port", "subcategory": "Target", "metric": metric, "objects": PORTS}
    resp = client.get(f"{client.api}/series", params=params)
    assert resp.status_code == 200, resp.text
    return {s["object"]: s.get("link") for s in resp.json()["series"]}


def test_no_speed_no_line(client) -> None:
    assert all(link["max"] is None for link in links(client).values())
    assert all(link is None for link in links(client, "Total_IOPS").values())  # IOPS: no link


def test_array_default_fc_32g(client) -> None:
    resp = client.put(f"{client.api}/port-settings", json={"fc_gbps": 32})
    assert resp.status_code == 200, resp.text
    for link in links(client).values():
        assert link["type"] == "FC"
        assert link["max_mbps"] == 3200
        assert link["max"] == 3200 * 1024  # the chart's unit is KB/s
        assert link["warn"] == 3200 * 1024 * 0.8


def test_bulk_override_changes_only_selected(client) -> None:
    client.put(f"{client.api}/port-settings", json={"fc_gbps": 32, "warn_pct": 0})
    resp = client.put(
        f"{client.api}/port-speeds", json={"ports": ["CL1-A", "CL3-A"], "speed_gbps": 16}
    )
    assert resp.json() == {"updated": 2}
    got = links(client)
    assert {p: v["max_mbps"] for p, v in got.items()} == {
        "CL1-A": 1600,
        "CL2-B": 3200,
        "CL3-A": 1600,
    }
    assert got["CL2-B"]["warn"] is None  # warn_pct 0 = no warning line

    listing = client.get(f"{client.api}/port-speeds").json()
    # Every port of the array, Target and Initiator.
    assert [p["port"] for p in listing["ports"]] == ["CL1-A", "CL2-B", "CL3-A", "CL5-A"]
    assert [p["override"] for p in listing["ports"]] == [True, False, True, False]

    client.post(f"{client.api}/port-speeds/clear", json={"ports": ["CL1-A"]})
    assert links(client)["CL1-A"]["max_mbps"] == 3200


def test_iscsi_type_and_factor(client) -> None:
    settings = {
        "default_type": "iSCSI",
        "iscsi_gbps": 10,
        "iscsi_mbps_per_gbps": 110,
        "fc_gbps": 32,
    }
    client.put(f"{client.api}/port-settings", json=settings)
    client.put(f"{client.api}/port-speeds", json={"ports": ["CL2-B"], "port_type": "FC"})
    got = links(client)
    assert got["CL1-A"]["type"] == "iSCSI" and got["CL1-A"]["max_mbps"] == 1100
    assert got["CL2-B"]["type"] == "FC" and got["CL2-B"]["max_mbps"] == 3200


def test_validation(client) -> None:
    assert (
        client.put(f"{client.api}/port-settings", json={"default_type": "SAS"}).status_code == 422
    )
    assert client.put(f"{client.api}/port-settings", json={"warn_pct": 100}).status_code == 422
    assert client.put(f"{client.api}/port-speeds", json={"ports": ["CL1-A"]}).status_code == 422
    resp = client.put(f"{client.api}/port-speeds", json={"ports": ["CL1-A"], "speed_gbps": -1})
    assert resp.status_code == 422
    assert client.get("/api/arrays/999/port-speeds").status_code == 404
