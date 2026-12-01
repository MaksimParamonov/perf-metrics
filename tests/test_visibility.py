from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.visibility import load_config, parse_config
from tests.test_api import upload

CONFIG = """
Cache:
  visible: [Write_Pending_Rate]
LDEV:
  visible: [Read_IOPS]
  subcategories:
    DP: { visible: [Read_Response_Time] }
"""


def test_parse_precedence() -> None:
    cfg = parse_config(CONFIG)
    assert cfg.warnings == []
    assert cfg.file_value("Cache", "CLPR", "Write_Pending_Rate") is True
    assert cfg.file_value("Cache", "CLPR", "Usage_Rate") is False
    assert cfg.file_value("LDEV", "Basic", "Read_IOPS") is True  # category list
    assert cfg.file_value("LDEV", "DP", "Read_IOPS") is False  # subcategory list replaces it
    assert cfg.file_value("LDEV", "DP", "Read_Response_Time") is True
    assert cfg.file_value("MPU", "", "Utilization_Rate") is None  # not configured → hidden
    assert cfg.default("MPU", "", "Utilization_Rate") is False


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("Cache: [a, b]", "must be a mapping"),
        ("Cache:\n  visible: Write_Pending_Rate", "list of metric names"),
        ("Cache:\n  visible: [a]\n  colour: red", "unknown key 'colour'"),
        ("Cache:\n  subcategories:\n    CLPR: {hidden: [a]}", "needs a 'visible' list"),
        ("Cache: {visible: [a]\n", "not valid YAML"),
        ("- just a list", "top level must be a mapping"),
    ],
)
def test_bad_config_warns_not_crashes(text: str, fragment: str) -> None:
    cfg = parse_config(text)
    assert any(fragment in w for w in cfg.warnings), cfg.warnings


def test_missing_file_warns(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "nope.yaml")
    assert cfg.categories == {} and "not found" in cfg.warnings[0]


def test_repo_config_is_valid() -> None:
    cfg = load_config(Path(__file__).parent.parent / "config" / "metrics.yaml")
    assert cfg.warnings == []
    assert "Total_IOPS" in cfg.categories["Port"].visible


@pytest.fixture
def client(tmp_path: Path, day1_archive: Path):
    config = tmp_path / "metrics.yaml"
    config.write_text(CONFIG, encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", metrics_config=config)
    with TestClient(create_app(settings)) as c:
        upload(c, day1_archive)
        c.array_id = c.get("/api/arrays").json()[0]["id"]
        yield c


def visible(client, category: str, subcategory: str = "") -> dict[str, bool]:
    params = {"category": category}
    if subcategory:
        params["subcategory"] = subcategory
    rows = client.get(f"/api/arrays/{client.array_id}/metrics", params=params).json()
    return {r["metric"]: r["visible"] for r in rows}


def test_metrics_api_has_visible_flag(client) -> None:
    assert visible(client, "Cache", "CLPR") == {"Usage_Rate": False, "Write_Pending_Rate": True}
    assert visible(client, "LDEV", "DP") == {"Read_IOPS": False, "Read_Response_Time": True}
    assert visible(client, "MPU") == {"Utilization_Rate": False}


def test_overrides_reset_and_listing(client) -> None:
    put = client.put(
        "/api/metric-visibility",
        json=[
            {"category": "MPU", "metric": "Utilization_Rate", "visible": True},
            {"category": "Cache", "subcategory": "CLPR", "metric": "Write_Pending_Rate",
             "visible": False},
            # Equal to the file default: not stored as an override.
            {"category": "Cache", "subcategory": "MPUnit", "metric": "Usage_Rate",
             "visible": False},
        ],
    )  # fmt: skip
    assert put.status_code == 200
    assert visible(client, "MPU") == {"Utilization_Rate": True}
    assert visible(client, "Cache", "CLPR")["Write_Pending_Rate"] is False
    assert visible(client, "Cache", "MPUnit")["Write_Pending_Rate"] is True  # other sub untouched

    rows = client.get("/api/metric-visibility", params={"category": "Cache"}).json()
    sources = {(r["subcategory"], r["metric"]): r["source"] for r in rows}
    assert sources[("CLPR", "Write_Pending_Rate")] == "override"
    assert sources[("MPUnit", "Usage_Rate")] == "file"
    assert len([r for r in rows if r["source"] == "override"]) == 1

    assert client.post("/api/metric-visibility/reset", json={"category": "Cache"}).json() == {
        "removed": 1
    }
    assert visible(client, "Cache", "CLPR")["Write_Pending_Rate"] is True
    assert visible(client, "MPU") == {"Utilization_Rate": True}  # other category kept
    assert client.post("/api/metric-visibility/reset").json() == {"removed": 1}
    assert visible(client, "MPU") == {"Utilization_Rate": False}


def test_overrides_survive_restart(tmp_path: Path, day1_archive: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", metrics_config=tmp_path / "none.yaml")
    item = {"category": "MPU", "metric": "Utilization_Rate", "visible": True}
    with TestClient(create_app(settings)) as c:
        upload(c, day1_archive)
        c.put("/api/metric-visibility", json=[item])
    with TestClient(create_app(settings)) as c:
        c.array_id = c.get("/api/arrays").json()[0]["id"]
        assert visible(c, "MPU") == {"Utilization_Rate": True}


def test_export_round_trip(client, tmp_path: Path) -> None:
    client.put(
        "/api/metric-visibility",
        json=[
            {"category": "MPU", "metric": "Utilization_Rate", "visible": True},
            {"category": "Cache", "subcategory": "StorageSystem", "metric": "Usage_Rate",
             "visible": True},
        ],
    )  # fmt: skip
    resp = client.get("/api/metric-visibility/export.yaml")
    assert resp.status_code == 200
    assert "attachment" in resp.headers["content-disposition"]
    exported = yaml.safe_load(resp.text)
    assert exported["MPU"] == {"visible": ["Utilization_Rate"]}
    assert exported["Cache"]["visible"] == ["Write_Pending_Rate"]
    assert exported["Cache"]["subcategories"] == {
        "StorageSystem": {"visible": ["Write_Pending_Rate", "Usage_Rate"]}
    }

    # The exported file, used as the defaults with no overrides, gives the same visibility.
    before = client.get("/api/metric-visibility").json()
    cfg = parse_config(resp.text)
    assert cfg.warnings == []
    for row in before:
        assert cfg.default(row["category"], row["subcategory"], row["metric"]) == row["visible"]
