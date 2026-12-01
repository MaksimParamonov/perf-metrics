"""Threshold lines: config parsing, rule matching, overrides API, /series payload."""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.thresholds import Rule, check_rule, load_config, match, parse_config
from tests.test_api import upload

REPO_CONFIG = Path(__file__).resolve().parent.parent / "config" / "thresholds.yaml"


def test_repo_config_is_clean() -> None:
    cfg = load_config(REPO_CONFIG)
    assert cfg.warnings == []
    assert cfg.rules[("MPU", "Utilization_Rate")] == Rule("MPU", "Utilization_Rate", 40, 80)
    assert cfg.rules[("LDEV", "Read_Hit_Rate")].direction == "below"


def test_parse_warnings_never_raise() -> None:
    cfg = parse_config(
        """
MPU:
  Utilization_Rate: { warning: 90, alert: 80 }   # alert below warning
  Other: { warning: high }
  Third: { warning: 5, color: red }
Cache: [not, a, mapping]
"""
    )
    assert ("MPU", "Utilization_Rate") not in cfg.rules
    assert ("MPU", "Third") in cfg.rules
    assert len(cfg.warnings) == 5
    assert parse_config(": bad: yaml: [").warnings


def test_check_rule() -> None:
    assert check_rule(Rule("LDEV", "Read_Hit_Rate", 80, 60, "below")) is None
    assert check_rule(Rule("LDEV", "Read_Hit_Rate", 60, 80, "below"))
    assert check_rule(Rule("MPU", "X"))  # no values
    assert check_rule(Rule("MPU", "X", 1, direction="sideways"))


def test_most_specific_rule_wins() -> None:
    rules = [
        Rule("*", "*Response_Time", 10, 20),
        Rule("*", "*_Response_Time", 11),
        Rule("Port", "*Response_Time", 5, 8),
        Rule("LDEV", "Read_Response_Time", 3),
    ]
    assert match(rules, "LDEV", "Read_Response_Time").warning == 3  # exact category and metric
    assert match(rules, "LDEV", "Write_Response_Time").warning == 11  # longer glob
    assert match(rules, "Port", "Total_Response_Time").warning == 5  # category before "*"
    assert match(rules, "MPU", "Utilization_Rate") is None


@pytest.fixture
def client(tmp_path: Path, day1_archive: Path):
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        upload(c, day1_archive)
        c.array_id = c.get("/api/arrays").json()[0]["id"]
        yield c


def series(client, category, subcategory, metric, objects):
    resp = client.get(
        f"/api/arrays/{client.array_id}/series",
        params={
            "category": category,
            "subcategory": subcategory,
            "metric": metric,
            "objects": objects,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_series_carries_threshold(client) -> None:
    body = series(client, "MPU", "", "Utilization_Rate", "MPU-010")
    assert body["threshold"] == {
        "warning": 40.0,
        "alert": 80.0,
        "direction": "above",
        "rule": "MPU/Utilization_Rate",
    }
    body = series(client, "LDEV", "DP", "Read_Response_Time", "00:00:01")
    assert body["threshold"]["rule"] == "*/*Response_Time"
    assert series(client, "LDEV", "DP", "Read_IOPS", "00:00:01")["threshold"] is None


def test_overrides_put_reset_export(client) -> None:
    rules = client.get("/api/thresholds").json()
    assert {r["source"] for r in rules} == {"file"}
    by_key = {(r["category"], r["metric"]): r for r in rules}

    # Change MPU, drop Cache, add an LDEV IOPS rule; keep the rest as they are.
    by_key[("MPU", "Utilization_Rate")] |= {"warning": 50, "alert": 90}
    del by_key[("Cache", "Write_Pending_Rate")]
    by_key[("LDEV", "Read_IOPS")] = {"category": "LDEV", "metric": "Read_IOPS", "alert": 1000}
    resp = client.put("/api/thresholds", json=list(by_key.values()))
    assert resp.json() == {"overrides": 3}

    after = {(r["category"], r["metric"]): r for r in client.get("/api/thresholds").json()}
    assert after[("MPU", "Utilization_Rate")]["warning"] == 50
    assert after[("MPU", "Utilization_Rate")]["source"] == "custom"
    assert after[("ParityGroup", "Utilization_Rate")]["source"] == "file"
    assert ("Cache", "Write_Pending_Rate") not in after
    assert series(client, "LDEV", "DP", "Read_IOPS", "00:00:01")["threshold"]["alert"] == 1000
    assert series(client, "Cache", "CLPR", "Write_Pending_Rate", "MPU-010/00")["threshold"] is None

    exported = yaml.safe_load(client.get("/api/thresholds/export.yaml").text)
    assert exported["MPU"]["Utilization_Rate"] == {"warning": 50, "alert": 90}
    assert "Cache" not in exported
    assert exported["LDEV"]["Read_Hit_Rate"] == {"warning": 80, "direction": "below"}

    assert client.post("/api/thresholds/reset").json() == {"removed": 3}
    assert {r["source"] for r in client.get("/api/thresholds").json()} == {"file"}


def test_put_rejects_bad_rules(client) -> None:
    bad = [{"category": "MPU", "metric": "Utilization_Rate", "warning": 90, "alert": 10}]
    resp = client.put("/api/thresholds", json=bad)
    assert resp.status_code == 422
    assert "alert must not be below warning" in resp.json()["detail"]
    dup = [{"category": "MPU", "metric": "U", "warning": 1}] * 2
    assert client.put("/api/thresholds", json=dup).status_code == 422
