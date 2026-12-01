"""Units per metric name. The single place for unit rules and conversion.

Values are stored as in the source; `unit_info` gives the source unit, the display unit and the
factor (display = stored × factor). The query service applies the factor, never the browser.
"""

import re
from dataclasses import dataclass

import duckdb

MPU_PROCESS_METRICS = re.compile(
    r"^(Asynchronous_Processing_.*|Backend|MF_External|MF_Target|Open_External|"
    r"Open_Initiator|Open_Target|Others)$"
)

# Names that look like a known unit but are not (checked first):
# AccessPath HIE usage "rates" range 0–276,000 on a B85, so they are not %; unit unknown.
NO_UNIT = re.compile(r"^(HIE_ISW|MPU_HIE)_Usage_Rate$")

# Source unit by name; first match wins.
RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^(Encryption_Module_|Compress_Accelerator_)"), "%"),
    (re.compile(r"(Transfer_Rate|XFR_Rate)$"), "KB/s"),
    (re.compile(r"Response_Time$"), "µs"),
    (re.compile(r"(Connected_Time|Disconnected_Time|^Average_CMR_Delay)$"), "µs"),
    (re.compile(r"(_IOPS|RIOPS)$"), "IOPS"),
    (re.compile(r"(_Count|^Differential_Track)$"), "count"),
    (re.compile(r"_Size$"), "MB"),
    (re.compile(r"(_Rate$|^Utilization_Rate)"), "%"),
]

# Source unit → (display unit, factor). Units not listed are shown as stored.
DISPLAY: dict[str, tuple[str, float]] = {
    "µs": ("ms", 0.001),
}


@dataclass(frozen=True)
class UnitInfo:
    source: str | None
    unit: str | None  # display unit
    factor: float = 1.0


def infer_unit(category: str, metric: str) -> str | None:
    """Unit of the values as stored (the source unit)."""
    if NO_UNIT.match(metric):
        return None
    for pattern, unit in RULES:
        if pattern.search(metric):
            return unit
    if category == "MPU" and MPU_PROCESS_METRICS.match(metric):
        return "%"
    return None


def unit_info(category: str, metric: str) -> UnitInfo:
    source = infer_unit(category, metric)
    if source in DISPLAY:
        unit, factor = DISPLAY[source]
        return UnitInfo(source, unit, factor)
    return UnitInfo(source, source, 1.0)


def upsert_catalog(cur: duckdb.DuckDBPyConnection, category: str, metric: str) -> None:
    info = unit_info(category, metric)
    cur.execute(
        "INSERT INTO metric_catalog (category, metric, unit, source_unit, factor) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET unit = excluded.unit, "
        "source_unit = excluded.source_unit, factor = excluded.factor",
        [category, metric, info.unit, info.source, info.factor],
    )


def sync_catalog(cur: duckdb.DuckDBPyConnection) -> int:
    """Re-apply the rules to every catalog row (run at startup). Returns rows changed."""
    changed = 0
    rows = cur.execute(
        "SELECT category, metric, unit, source_unit, factor FROM metric_catalog"
    ).fetchall()
    for category, metric, unit, source, factor in rows:
        info = unit_info(category, metric)
        if (unit, source, factor) != (info.unit, info.source, info.factor):
            upsert_catalog(cur, category, metric)
            changed += 1
    return changed
