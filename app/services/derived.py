"""Derived metrics: computed at query time from two stored metrics, never stored.

value = numerator / denominator × factor, null when the denominator is 0. Downsampled from bucket
sums (sum(numerator) / sum(denominator)), so a bucket is the true ratio of its totals, not an
average of per-sample ratios. Add an entry to DERIVED to offer a new one.
"""

from dataclasses import dataclass

from app.db.connection import Database


@dataclass(frozen=True)
class DerivedMetric:
    category: str
    metric: str
    numerator: str
    denominator: str
    unit: str
    factor: float = 1.0
    description: str = ""
    source: str = "et2"  # export format whose metrics it combines


DERIVED: list[DerivedMetric] = [
    DerivedMetric(
        category="Port",
        metric="Block_Size",
        numerator="Total_Transfer_Rate",  # KB/s
        denominator="Total_IOPS",
        unit="KB",
        description="Average I/O size: transfer rate / IOPS",
    ),
]


def find(category: str, metric: str, source: str = "et2") -> DerivedMetric | None:
    for d in DERIVED:
        if d.source == source and d.category == category and d.metric == metric:
            return d
    return None


def names_by_category() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for d in DERIVED:
        out.setdefault(d.category, set()).add(d.metric)
    return out


def available(
    db: Database,
    array_id: int | None,
    category: str,
    subcategory: str | None,
    source: str = "et2",
) -> list[tuple[DerivedMetric, str, int]]:
    """Derived metrics offered for a category (optionally one subcategory) of one array, or of any
    array when array_id is None: (metric, subcategory, number of objects having both sources)."""
    out = []
    for d in DERIVED:
        if d.category != category or d.source != source:
            continue
        sql = """
            SELECT subcategory, count(*) FROM (
                SELECT subcategory, object_id FROM series
                WHERE source = ? AND category = ? AND metric IN (?, ?)
                  AND (? IS NULL OR array_id = ?) AND (? IS NULL OR subcategory = ?)
                GROUP BY subcategory, object_id HAVING count(DISTINCT metric) = 2
            ) GROUP BY subcategory ORDER BY subcategory
        """
        params = [source, category, d.numerator, d.denominator, array_id, array_id,
                  subcategory, subcategory]  # fmt: skip
        with db.read() as cur:
            for sub, n in cur.execute(sql, params).fetchall():
                out.append((d, sub, n))
    return out


def triples(db: Database) -> set[tuple[str, str, str]]:
    """(category, subcategory, metric) of every derived metric available in any array."""
    out: set[tuple[str, str, str]] = set()
    for category in {d.category for d in DERIVED}:
        for d, sub, _ in available(db, None, category, None):
            out.add((category, sub, d.metric))
    return out
