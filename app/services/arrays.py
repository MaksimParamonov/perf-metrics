"""Array read models."""

from app.db.connection import Database

ARRAYS_SQL = """
SELECT a.id, a.serial, a.model, a.name,
       min(u.period_from) AS data_from, max(u.period_to) AS data_to,
       count(u.id) AS uploads
FROM arrays a
LEFT JOIN uploads u ON u.array_id = a.id AND u.status IN ('done', 'partial')
{where}
GROUP BY a.id, a.serial, a.model, a.name
ORDER BY coalesce(a.name, a.serial)
"""


def _rows(db: Database, where: str = "", params: list | None = None) -> list[dict]:
    with db.read() as cur:
        res = cur.execute(ARRAYS_SQL.format(where=where), params or [])
        cols = [c[0] for c in res.description]
        out = [dict(zip(cols, r, strict=True)) for r in res.fetchall()]
    for a in out:
        a["display_name"] = a["name"] or f"{a['model'] or 'Array'} {a['serial']}"
    return out


def list_arrays(db: Database) -> list[dict]:
    return _rows(db)


def get_array(db: Database, array_id: int) -> dict | None:
    rows = _rows(db, "WHERE a.id = ?", [array_id])
    return rows[0] if rows else None
