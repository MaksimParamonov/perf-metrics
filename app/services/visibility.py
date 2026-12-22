"""Metric visibility: defaults from config/metrics.yaml, user overrides in the DB.

Effective visibility of (category, subcategory, metric) of one export format (`source`):
  DB override → YAML subcategory list (if that subcategory has one) → YAML category list → hidden.
Export Tool 2 categories are at the top level of the YAML; Export Tool 1 categories sit under
the top-level key `et1:` in the same format.
"""

import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.db.connection import Database
from app.services import derived

log = logging.getLogger(__name__)

Key = tuple[str, str, str]  # (category, subcategory, metric)


@dataclass
class CategoryDefaults:
    visible: list[str] | None = None
    subcategories: dict[str, list[str]] = field(default_factory=dict)


ET1, ET2 = "et1", "et2"


@dataclass
class VisibilityConfig:
    categories: dict[str, CategoryDefaults] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    et1: "VisibilityConfig | None" = None  # the `et1:` section

    def for_source(self, source: str) -> "VisibilityConfig":
        if source == ET1:
            return self.et1 or VisibilityConfig()
        return self

    def file_value(self, category: str, subcategory: str, metric: str) -> bool | None:
        """Visibility from the YAML, or None when the YAML says nothing about this metric."""
        cat = self.categories.get(category)
        if cat is None:
            return None
        if subcategory in cat.subcategories:
            return metric in cat.subcategories[subcategory]
        if cat.visible is not None:
            return metric in cat.visible
        return None

    def default(self, category: str, subcategory: str, metric: str) -> bool:
        return bool(self.file_value(category, subcategory, metric))


def _names(value, where: str, warnings: list[str]) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        warnings.append(f"{where}: 'visible' must be a list of metric names; ignored")
        return None
    return list(dict.fromkeys(value))


def parse_config(text: str, source: str = "metrics.yaml") -> VisibilityConfig:
    """Parse and validate. Problems become warnings (logged), never exceptions."""
    cfg = VisibilityConfig()
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        cfg.warnings.append(f"{source}: not valid YAML ({exc}); all metrics hidden by default")
        return cfg
    if data is None:
        return cfg
    if not isinstance(data, dict):
        cfg.warnings.append(f"{source}: top level must be a mapping of categories; ignored")
        return cfg
    et1 = data.pop(ET1, None)
    _parse_categories(data, source, cfg)
    if et1 is not None:
        cfg.et1 = VisibilityConfig()
        if isinstance(et1, dict):
            _parse_categories(et1, f"{source}: et1", cfg.et1)
        else:
            cfg.warnings.append(f"{source}: 'et1' must be a mapping of categories; ignored")
        cfg.warnings.extend(cfg.et1.warnings)
        cfg.et1.warnings = []
    return cfg


def _parse_categories(data: dict, source: str, cfg: VisibilityConfig) -> None:
    for category, body in data.items():
        where = f"{source}: {category}"
        if not isinstance(body, dict):
            cfg.warnings.append(f"{where}: must be a mapping with 'visible'; ignored")
            continue
        cat = CategoryDefaults()
        for key, value in body.items():
            if key == "visible":
                cat.visible = _names(value, where, cfg.warnings)
            elif key == "subcategories":
                if not isinstance(value, dict):
                    cfg.warnings.append(f"{where}: 'subcategories' must be a mapping; ignored")
                    continue
                for sub, sub_body in value.items():
                    sub_where = f"{where}/{sub}"
                    if not isinstance(sub_body, dict) or "visible" not in sub_body:
                        cfg.warnings.append(f"{sub_where}: needs a 'visible' list; ignored")
                        continue
                    for extra in set(sub_body) - {"visible"}:
                        cfg.warnings.append(f"{sub_where}: unknown key '{extra}'; ignored")
                    names = _names(sub_body["visible"], sub_where, cfg.warnings)
                    if names is not None:
                        cat.subcategories[str(sub)] = names
            else:
                cfg.warnings.append(f"{where}: unknown key '{key}'; ignored")
        cfg.categories[str(category)] = cat


def load_config(path: Path) -> VisibilityConfig:
    if not path.is_file():
        cfg = VisibilityConfig()
        cfg.warnings.append(f"{path}: not found; all metrics hidden by default")
    else:
        cfg = parse_config(path.read_text(encoding="utf-8"), str(path))
    for warning in cfg.warnings:
        log.warning("Metric visibility config: %s", warning)
    return cfg


def check_known_metrics(
    cfg: VisibilityConfig, known: dict[str, set[str]], source: str = ET2
) -> list[str]:
    """Warn about YAML metric names never seen in loaded data (only for categories with data)."""
    warnings = []
    prefix = "et1: " if source == ET1 else ""
    for category, cat in cfg.for_source(source).categories.items():
        seen = known.get(category)
        if not seen:
            continue
        names = list(cat.visible or [])
        for sub_names in cat.subcategories.values():
            names.extend(sub_names)
        for name in sorted(set(names) - seen):
            warnings.append(f"{prefix}{category}: metric '{name}' not found in loaded data")
    for warning in warnings:
        log.warning("Metric visibility config: %s", warning)
    return warnings


# ---------------------------------------------------------------- DB side


def overrides(db: Database, source: str = ET2) -> dict[Key, bool]:
    with db.read() as cur:
        rows = cur.execute(
            "SELECT category, subcategory, metric, visible FROM metric_visibility WHERE source = ?",
            [source],
        ).fetchall()
    return {(c, s, m): v for c, s, m, v in rows}


def known_triples(db: Database, extra: Iterable[Key] = (), source: str = ET2) -> set[Key]:
    """Every (category, subcategory, metric) of `source` seen in any array, plus `extra`."""
    with db.read() as cur:
        rows = cur.execute(
            "SELECT DISTINCT category, subcategory, metric FROM series WHERE source = ?", [source]
        ).fetchall()
    return {tuple(r) for r in rows} | set(extra)


def effective(
    cfg: VisibilityConfig, ovr: dict[Key, bool], key: Key, source: str = ET2
) -> tuple[bool, str]:
    if key in ovr:
        return ovr[key], "override"
    value = cfg.for_source(source).file_value(*key)
    if value is not None:
        return value, "file"
    return False, "default"


def _keys(db: Database, cfg: VisibilityConfig, extra: Iterable[Key], source: str) -> set[Key]:
    derived_keys = derived.triples(db) if source == ET2 else set()
    return known_triples(db, extra, source) | derived_keys | set(overrides(db, source))


def listing(
    db: Database,
    cfg: VisibilityConfig,
    category: str | None = None,
    subcategory: str | None = None,
    extra: Iterable[Key] = (),
    source: str = ET2,
) -> list[dict]:
    """Effective visibility of one export format. `source` in each row is where the value
    comes from (override | file | default), not the export format."""
    ovr = overrides(db, source)
    rows = []
    for key in sorted(_keys(db, cfg, extra, source)):
        c, s, m = key
        if category is not None and c != category:
            continue
        if subcategory is not None and s != subcategory:
            continue
        visible, origin = effective(cfg, ovr, key, source)
        rows.append(
            {"category": c, "subcategory": s, "metric": m, "visible": visible, "source": origin}
        )
    return rows


def set_many(db: Database, cfg: VisibilityConfig, items: list[dict], source: str = ET2) -> int:
    """Store overrides. An override equal to the file default is removed instead of stored."""
    defaults = cfg.for_source(source)
    with db.transaction(exclusive=False) as cur:
        for item in items:
            key = (item["category"], item.get("subcategory") or "", item["metric"])
            cur.execute(
                "DELETE FROM metric_visibility "
                "WHERE source = ? AND category = ? AND subcategory = ? AND metric = ?",
                [source, *key],
            )
            if bool(item["visible"]) != defaults.default(*key):
                cur.execute(
                    "INSERT INTO metric_visibility "
                    "(source, category, subcategory, metric, visible) VALUES (?, ?, ?, ?, ?)",
                    [source, *key, item["visible"]],
                )
    return len(items)


def reset(
    db: Database, category: str | None = None, subcategory: str | None = None, source: str = ET2
) -> int:
    sql = "DELETE FROM metric_visibility WHERE source = ?"
    params: list = [source]
    if category is not None:
        sql += " AND category = ?"
        params.append(category)
        if subcategory is not None:
            sql += " AND subcategory = ?"
            params.append(subcategory)
    with db.transaction(exclusive=False) as cur:
        return len(cur.execute(sql + " RETURNING 1", params).fetchall())


def _export_section(
    db: Database, cfg: VisibilityConfig, extra: Iterable[Key], source: str
) -> dict[str, dict]:
    """Effective settings of one export format as {category: {visible, subcategories}}."""
    defaults = cfg.for_source(source)
    ovr = overrides(db, source)
    keys = _keys(db, cfg, extra, source)
    # YAML-only names (metrics not in data yet) are kept so an export does not drop them.
    for c, cat in defaults.categories.items():
        subs = {s for (kc, s, _) in keys if kc == c} or {""}
        for s in subs:
            names = cat.subcategories.get(s, cat.visible or [])
            keys |= {(c, s, m) for m in names}
    by_cat: dict[str, dict[str, list[str]]] = {}
    for key in sorted(keys):
        c, s, m = key
        sub_sets = by_cat.setdefault(c, {})
        sub_sets.setdefault(s, [])
        if effective(cfg, ovr, key, source)[0]:
            sub_sets[s].append(m)

    def ordered(category: str, names: Iterable[str]) -> list[str]:
        cat = defaults.categories.get(category)
        hint = list(cat.visible or []) if cat else []
        rank = {n: i for i, n in enumerate(hint)}
        return sorted(set(names), key=lambda n: (rank.get(n, len(rank)), n))

    out: dict[str, dict] = {}
    for c in sorted(by_cat):
        sub_sets = {s: tuple(ordered(c, names)) for s, names in by_cat[c].items()}
        common, _ = Counter(sub_sets.values()).most_common(1)[0]
        if not any(sub_sets.values()) and c not in defaults.categories:
            continue  # nothing visible and nothing configured: leave the category out
        entry: dict = {"visible": list(common)}
        diff = {s: list(v) for s, v in sorted(sub_sets.items()) if v != common and s}
        if diff:
            entry["subcategories"] = {s: {"visible": v} for s, v in diff.items()}
        out[c] = entry
    return out


def export_yaml(db: Database, cfg: VisibilityConfig, extra: Iterable[Key] = ()) -> str:
    """Effective settings of both formats in the config/metrics.yaml format.

    Per category the most common visible set across its subcategories becomes `visible`;
    subcategories with a different set get their own entry. Loading the result as the YAML
    (with no overrides) gives the same effective visibility. ET1 goes under `et1:`."""
    out = _export_section(db, cfg, extra, ET2)
    et1 = _export_section(db, cfg, (), ET1)
    if et1:
        out[ET1] = et1
    header = (
        "# Exported effective metric visibility (defaults + UI overrides).\n"
        "# Save as config/metrics.yaml to make these the defaults.\n"
    )
    return header + yaml.safe_dump(out, sort_keys=False, default_flow_style=None, width=100)
