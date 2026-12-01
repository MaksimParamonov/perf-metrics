"""Threshold lines: defaults from config/thresholds.yaml, user overrides in the DB.

A rule is keyed by (category, metric pattern). `category` may be "*" (any category) and the metric
may be a glob (`*Response_Time`). Values are in display units (ms, %, ...). For a concrete
(category, metric) the most specific rule wins: exact category before "*", exact metric before a
glob, a longer glob before a shorter one.
"""

import logging
import math
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from app.db.connection import Database

log = logging.getLogger(__name__)

DIRECTIONS = ("above", "below")
RuleKey = tuple[str, str]  # (category or "*", metric or glob)


@dataclass(frozen=True)
class Rule:
    category: str
    metric: str
    warning: float | None = None
    alert: float | None = None
    direction: str = "above"

    @property
    def key(self) -> RuleKey:
        return (self.category, self.metric)

    def values(self) -> dict:
        return {"warning": self.warning, "alert": self.alert, "direction": self.direction}


@dataclass
class ThresholdConfig:
    rules: dict[RuleKey, Rule] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def check_rule(rule: Rule) -> str | None:
    """Problem with a rule, or None when it is valid."""
    if not rule.category or not rule.metric:
        return "category and metric are required"
    if rule.direction not in DIRECTIONS:
        return "direction must be above or below"
    values = [v for v in (rule.warning, rule.alert) if v is not None]
    if not values:
        return "needs a warning or an alert value"
    if not all(math.isfinite(v) for v in values):
        return "values must be finite numbers"
    if rule.warning is not None and rule.alert is not None:
        if rule.direction == "above" and rule.alert < rule.warning:
            return "alert must not be below warning for direction 'above'"
        if rule.direction == "below" and rule.alert > rule.warning:
            return "alert must not be above warning for direction 'below'"
    return None


def _number(value, where: str, warnings: list[str]) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        warnings.append(f"{where}: must be a number; ignored")
        return None
    return float(value)


def parse_config(text: str, source: str = "thresholds.yaml") -> ThresholdConfig:
    """Parse and validate. Problems become warnings, never exceptions."""
    cfg = ThresholdConfig()
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        cfg.warnings.append(f"{source}: not valid YAML ({exc}); no threshold lines")
        return cfg
    if data is None:
        return cfg
    if not isinstance(data, dict):
        cfg.warnings.append(f"{source}: top level must be a mapping of categories; ignored")
        return cfg
    for category, metrics in data.items():
        if not isinstance(metrics, dict):
            cfg.warnings.append(f"{source}: {category}: must be a mapping of metrics; ignored")
            continue
        for metric, body in metrics.items():
            where = f"{source}: {category}/{metric}"
            if not isinstance(body, dict):
                cfg.warnings.append(f"{where}: must be a mapping; ignored")
                continue
            for extra in set(body) - {"warning", "alert", "direction"}:
                cfg.warnings.append(f"{where}: unknown key '{extra}'; ignored")
            rule = Rule(
                str(category),
                str(metric),
                _number(body.get("warning"), f"{where}.warning", cfg.warnings),
                _number(body.get("alert"), f"{where}.alert", cfg.warnings),
                str(body.get("direction", "above")),
            )
            problem = check_rule(rule)
            if problem:
                cfg.warnings.append(f"{where}: {problem}; ignored")
                continue
            cfg.rules[rule.key] = rule
    return cfg


def load_config(path: Path) -> ThresholdConfig:
    if not path.is_file():
        cfg = ThresholdConfig()
        cfg.warnings.append(f"{path}: not found; no default threshold lines")
    else:
        cfg = parse_config(path.read_text(encoding="utf-8"), str(path))
    for warning in cfg.warnings:
        log.warning("Threshold config: %s", warning)
    return cfg


# ---------------------------------------------------------------- effective rules


def _overrides(db: Database) -> dict[RuleKey, Rule | None]:
    """DB overrides; None marks a file rule removed in the UI."""
    with db.read() as cur:
        rows = cur.execute(
            "SELECT category, metric, warning, alert, direction, removed FROM threshold_overrides"
        ).fetchall()
    return {(c, m): None if removed else Rule(c, m, w, a, d) for c, m, w, a, d, removed in rows}


def effective(db: Database, cfg: ThresholdConfig) -> dict[RuleKey, tuple[Rule, str]]:
    """Rule per key with its source: file | custom."""
    out = {k: (r, "file") for k, r in cfg.rules.items()}
    for key, rule in _overrides(db).items():
        if rule is None:
            out.pop(key, None)
        else:
            out[key] = (rule, "custom")
    return out


def listing(db: Database, cfg: ThresholdConfig) -> list[dict]:
    rows = [asdict(r) | {"source": src} for r, src in effective(db, cfg).values()]
    return sorted(rows, key=lambda r: (r["category"] == "*", r["category"], r["metric"]))


def _specificity(rule: Rule, metric: str) -> tuple:
    exact_metric = rule.metric == metric
    return (rule.category != "*", exact_metric, len(rule.metric))


def match(rules: list[Rule], category: str, metric: str) -> Rule | None:
    candidates = [
        r
        for r in rules
        if r.category in (category, "*") and (r.metric == metric or fnmatchcase(metric, r.metric))
    ]
    return max(candidates, key=lambda r: _specificity(r, metric), default=None)


def lookup(db: Database, cfg: ThresholdConfig, category: str, metric: str) -> dict | None:
    """Threshold for one metric, as sent to the chart, or None."""
    rules = [r for r, _ in effective(db, cfg).values()]
    rule = match(rules, category, metric)
    return rule.values() | {"rule": f"{rule.category}/{rule.metric}"} if rule else None


def replace_all(db: Database, cfg: ThresholdConfig, rules: list[Rule]) -> int:
    """Make `rules` the effective set: store only differences from the file as overrides."""
    for rule in rules:
        problem = check_rule(rule)
        if problem:
            raise ValueError(f"{rule.category}/{rule.metric}: {problem}")
    wanted = {r.key: r for r in rules}
    if len(wanted) != len(rules):
        raise ValueError("duplicate (category, metric) rule")
    with db.transaction(exclusive=False) as cur:
        cur.execute("DELETE FROM threshold_overrides")
        stored = 0
        for key, rule in wanted.items():
            if cfg.rules.get(key) == rule:
                continue
            cur.execute(
                "INSERT INTO threshold_overrides VALUES (?, ?, ?, ?, ?, false)",
                [rule.category, rule.metric, rule.warning, rule.alert, rule.direction],
            )
            stored += 1
        for key in set(cfg.rules) - set(wanted):
            cur.execute(
                "INSERT INTO threshold_overrides VALUES (?, ?, NULL, NULL, 'above', true)",
                list(key),
            )
            stored += 1
    return stored


def reset(db: Database) -> int:
    with db.transaction(exclusive=False) as cur:
        return len(cur.execute("DELETE FROM threshold_overrides RETURNING 1").fetchall())


def export_yaml(db: Database, cfg: ThresholdConfig) -> str:
    out: dict[str, dict] = {}
    for rule, _ in sorted(effective(db, cfg).values(), key=lambda x: x[0].key):
        body: dict = {}
        if rule.warning is not None:
            body["warning"] = _plain(rule.warning)
        if rule.alert is not None:
            body["alert"] = _plain(rule.alert)
        if rule.direction != "above":
            body["direction"] = rule.direction
        out.setdefault(rule.category, {})[rule.metric] = body
    header = (
        "# Exported effective threshold lines (defaults + UI changes).\n"
        "# Save as config/thresholds.yaml to make these the defaults.\n"
    )
    return header + yaml.safe_dump(out, sort_keys=False, default_flow_style=None, width=100)


def _plain(v: float) -> int | float:
    return int(v) if float(v).is_integer() else v
