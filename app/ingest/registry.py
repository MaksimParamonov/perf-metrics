"""Map archive member paths to (category, subcategory, metric)."""

from dataclasses import dataclass

from app.ingest.metadata import METADATA_NAME

# Category folders seen in real exports. Others still load by the generic rule,
# with a warning.
KNOWN_CATEGORIES = frozenset({
    "AccessPath", "BackendPort", "Cache", "LDEV", "LU", "MPU", "ParityGroup", "Port", "PortError",
    "TrueCopy", "UR",
})  # fmt: skip


@dataclass(frozen=True)
class MetricFile:
    category: str
    subcategory: str  # "" when the category has no subcategory folders
    metric: str


def classify(parts: tuple[str, ...]) -> MetricFile | None:
    """`parts` is the logical path below the export root without extensions.
    Returns None for paths that are not metric files (metadata, unexpected depth)."""
    if parts == (METADATA_NAME,):
        return None
    if len(parts) == 2:
        return MetricFile(parts[0], "", parts[1])
    if len(parts) == 3:
        return MetricFile(parts[0], parts[1], parts[2])
    return None
