"""Parse export_metadata.csv: array identity and sampling interval.

The upload period is not taken from here (From/To are usually empty); it is the min/max
timestamp found in the data, computed by the loader.
"""

import csv
import io
import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

METADATA_NAME = "export_metadata"


class MetadataError(Exception):
    pass


@dataclass(frozen=True)
class ExportMetadata:
    serial: str
    model: str | None
    sampling_sec: int | None  # None if missing/invalid → infer from data
    period_from: datetime | None
    period_to: datetime | None


def _parse_dt(value: str) -> datetime | None:
    value = value.strip()
    for fmt in ("%Y/%m/%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def parse_metadata(data: bytes) -> ExportMetadata:
    text = data.decode("utf-8-sig", errors="replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        raise MetadataError("export_metadata.csv has no data row")
    row = {(k or "").strip(): (v or "").strip() for k, v in rows[0].items()}
    serial = row.get("Serial Number", "")
    if not serial:
        raise MetadataError("export_metadata.csv has no Serial Number")
    sampling_sec = None
    try:
        minutes = int(row.get("Sampling", ""))
        if minutes >= 1:
            sampling_sec = minutes * 60
    except ValueError:
        pass
    return ExportMetadata(
        serial=serial,
        model=row.get("Product Name") or None,
        sampling_sec=sampling_sec,
        period_from=_parse_dt(row.get("From", "")),
        period_to=_parse_dt(row.get("To", "")),
    )


def infer_interval_sec(timestamps: Iterable[datetime]) -> int | None:
    """Median step between distinct sorted timestamps, in seconds."""
    ts = sorted(set(timestamps))
    steps = [(b - a).total_seconds() for a, b in zip(ts, ts[1:], strict=False)]
    steps = [s for s in steps if s > 0]
    if not steps:
        return None
    return int(statistics.median(steps))
