"""Port link speeds for the bandwidth line on Port transfer-rate charts.

The exports do not say whether a port is FC or iSCSI (PortError lists every port under both), so
each array has a default port type and a default speed per type; single ports can override their
speed and/or type. Effective speed = port override, else the array default for the port's type,
else none (no line). Max = speed × MB/s per Gb/s (100 for FC, configurable for iSCSI), drawn in
the chart's unit KB/s (1 MB = 1024 KB, as the export's KB/s and MB units).
"""

from dataclasses import asdict, dataclass

from app.db.connection import Database
from app.services.query import natural_key

PORT_TYPES = ("FC", "iSCSI")
FC_MBPS_PER_GBPS = 100.0
KB_PER_MB = 1024


def applies(category: str, metric: str) -> bool:
    """Charts that get the bandwidth line."""
    return category == "Port" and metric.endswith("_Transfer_Rate")


@dataclass
class PortSettings:
    default_type: str = "FC"
    fc_gbps: float | None = None
    iscsi_gbps: float | None = None
    iscsi_mbps_per_gbps: float = 100.0
    warn_pct: float = 80.0  # warning line at this % of max; 0 = none


def check_settings(s: PortSettings) -> str | None:
    if s.default_type not in PORT_TYPES:
        return "default_type must be FC or iSCSI"
    for name in ("fc_gbps", "iscsi_gbps"):
        v = getattr(s, name)
        if v is not None and not 0 < v <= 1000:
            return f"{name} must be between 0 and 1000 Gb/s"
    if not 0 < s.iscsi_mbps_per_gbps <= 1000:
        return "iscsi_mbps_per_gbps must be between 0 and 1000"
    if not 0 <= s.warn_pct < 100:
        return "warn_pct must be from 0 to 99"
    return None


def get_settings(db: Database, array_id: int) -> PortSettings:
    with db.read() as cur:
        row = cur.execute(
            "SELECT default_type, fc_gbps, iscsi_gbps, iscsi_mbps_per_gbps, warn_pct "
            "FROM array_port_settings WHERE array_id = ?",
            [array_id],
        ).fetchone()
    return PortSettings(*row) if row else PortSettings()


def put_settings(db: Database, array_id: int, s: PortSettings) -> PortSettings:
    problem = check_settings(s)
    if problem:
        raise ValueError(problem)
    with db.transaction(exclusive=False) as cur:
        cur.execute("DELETE FROM array_port_settings WHERE array_id = ?", [array_id])
        cur.execute(
            "INSERT INTO array_port_settings VALUES (?, ?, ?, ?, ?, ?)",
            [array_id, *asdict(s).values()],
        )
    return s


def _overrides(db: Database, array_id: int) -> dict[str, tuple[float | None, str | None]]:
    with db.read() as cur:
        rows = cur.execute(
            "SELECT port_id, speed_gbps, port_type FROM port_speed_overrides WHERE array_id = ?",
            [array_id],
        ).fetchall()
    return {p: (speed, typ) for p, speed, typ in rows}


def _link(s: PortSettings, override: tuple[float | None, str | None] | None) -> dict:
    o_speed, o_type = override or (None, None)
    port_type = o_type or s.default_type
    default_speed = s.fc_gbps if port_type == "FC" else s.iscsi_gbps
    speed = o_speed if o_speed is not None else default_speed
    out = {
        "type": port_type,
        "speed_gbps": speed,
        "override": override is not None,
        "override_speed_gbps": o_speed,
        "override_type": o_type,
        "max": None,
        "warn": None,
    }
    if speed:
        factor = FC_MBPS_PER_GBPS if port_type == "FC" else s.iscsi_mbps_per_gbps
        max_mbps = speed * factor
        out["max_mbps"] = max_mbps
        out["max"] = max_mbps * KB_PER_MB
        out["warn"] = out["max"] * s.warn_pct / 100 if s.warn_pct else None
    return out


def links(db: Database, array_id: int, ports: list[str]) -> dict[str, dict]:
    """Effective type, speed and line values (KB/s) per port."""
    s = get_settings(db, array_id)
    ovr = _overrides(db, array_id)
    return {p: _link(s, ovr.get(p)) for p in ports}


def listing(db: Database, array_id: int) -> dict:
    """Array defaults plus every port of the array (Port category) with its effective speed."""
    with db.read() as cur:
        ports = [
            r[0]
            for r in cur.execute(
                "SELECT DISTINCT object_id FROM series WHERE array_id = ? AND category = 'Port'",
                [array_id],
            ).fetchall()
        ]
    ports = sorted(set(ports) | set(_overrides(db, array_id)), key=natural_key)
    eff = links(db, array_id, ports)
    return {
        "settings": asdict(get_settings(db, array_id)),
        "ports": [{"port": p} | eff[p] for p in ports],
    }


def set_overrides(
    db: Database, array_id: int, ports: list[str], speed_gbps: float | None, port_type: str | None
) -> int:
    """One action for many ports. Both None clears their overrides."""
    if port_type is not None and port_type not in PORT_TYPES:
        raise ValueError("port_type must be FC or iSCSI")
    if speed_gbps is not None and not 0 < speed_gbps <= 1000:
        raise ValueError("speed_gbps must be between 0 and 1000 Gb/s")
    if not ports:
        raise ValueError("no ports given")
    with db.transaction(exclusive=False) as cur:
        for port in dict.fromkeys(ports):
            cur.execute(
                "DELETE FROM port_speed_overrides WHERE array_id = ? AND port_id = ?",
                [array_id, port],
            )
            if speed_gbps is not None or port_type is not None:
                cur.execute(
                    "INSERT INTO port_speed_overrides VALUES (?, ?, ?, ?)",
                    [array_id, port, speed_gbps, port_type],
                )
    return len(set(ports))
