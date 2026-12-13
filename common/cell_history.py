"""Cell-level change history for the spreadsheet grids.

Every committed cell edit on the Production Management and Projects grids is
recorded here as one row: which grid, which row, which field, the value
before and after, who made the change and when. The grid's "Change history"
panel reads it back through ``GET /api/collab/history``.

``activity_audit_log`` (common/audit.py) stays as the coarse, per-request
log; this table answers "who changed this cell, from what, to what".

Recording must never break the user's save, so every write swallows its own
errors (the same rule as ``write_activity_log``).
"""

import logging
import uuid
from datetime import date, datetime
from decimal import Decimal

from database.connection import get_db_cursor

log = logging.getLogger(__name__)

# Grid identifiers shared with the frontend (SheetGrid.gridId).
GRID_PRODUCTION = "production"
GRID_PROJECTS = "projects"

# Values longer than this are truncated in the history (TEXT holds 64 KB, but
# a history row should stay readable).
_MAX_VALUE_LENGTH = 4000

CREATE_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS cell_change_history (
        id                  BIGINT AUTO_INCREMENT PRIMARY KEY,
        grid                VARCHAR(40)  NOT NULL,
        row_id              VARCHAR(100) NOT NULL,
        field               VARCHAR(80)  NOT NULL,
        old_value           TEXT         DEFAULT NULL,
        new_value           TEXT         DEFAULT NULL,
        changed_by_user_id  VARCHAR(20)  NOT NULL,
        changed_by_name     VARCHAR(100) DEFAULT NULL,
        batch_id            VARCHAR(40)  DEFAULT NULL,
        source              VARCHAR(40)  DEFAULT NULL,
        changed_at          TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
        INDEX idx_cch_cell (grid, row_id, field, changed_at),
        INDEX idx_cch_row (grid, row_id, changed_at),
        INDEX idx_cch_actor (changed_by_user_id, changed_at),
        INDEX idx_cch_batch (batch_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

# Sources the grid reports for a change (anything else is stored as "edit").
_SOURCES = {"edit", "paste", "fill", "bulk", "replace", "undo", "redo", "clear", "status"}


def new_batch_id():
    """An id that groups the cells changed by one user action (one paste)."""
    return uuid.uuid4().hex[:20]


def normalize_source(source):
    text = (source or "").strip().lower()
    return text if text in _SOURCES else "edit"


def _as_text(value):
    """Canonical text for a stored value: dates as ISO, numbers without
    trailing zeros, blanks as None — so 1.50 and "1.5" compare equal."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value)).normalize()
        # normalize() turns 100 into 1E+2; format back to plain notation.
        text = format(number, "f")
        return text
    text = str(value).strip()
    if text in ("", "-", "—"):
        return None
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        # "2026-08-20T00:00:00" from to_iso() → "2026-08-20".
        if text[10:] in ("", "T00:00:00", " 00:00:00"):
            return text[:10]
    try:
        number = Decimal(text)
        if number.is_finite() and text.replace(".", "", 1).lstrip("-").isdigit():
            return format(number.normalize(), "f")
    except Exception:
        pass
    return text


def diff_values(old_row, new_row, fields):
    """[(field, old, new)] for the [fields] whose canonical text changed."""
    changes = []
    for field in fields:
        old = _as_text((old_row or {}).get(field))
        new = _as_text((new_row or {}).get(field))
        if old != new:
            changes.append((field, old, new))
    return changes


def record_cell_changes(grid, row_id, changes, user, batch_id=None, source=None):
    """Insert one history row per (field, old, new) in [changes].

    [user] is the ``get_user`` row of whoever made the change.
    """
    if not changes or not row_id:
        return
    user = user or {}
    user_id = str(user.get("user_id") or "")
    name = user.get("name")
    src = normalize_source(source)
    params = [
        (
            grid,
            str(row_id),
            field,
            None if old is None else str(old)[:_MAX_VALUE_LENGTH],
            None if new is None else str(new)[:_MAX_VALUE_LENGTH],
            user_id,
            name,
            batch_id,
            src,
        )
        for field, old, new in changes
    ]
    try:
        with get_db_cursor(commit=True) as cursor:
            cursor.executemany(
                """
                INSERT INTO cell_change_history
                    (grid, row_id, field, old_value, new_value,
                     changed_by_user_id, changed_by_name, batch_id, source)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                params,
            )
    except Exception:  # pragma: no cover - auditing never blocks a save
        log.exception("Failed to record cell history for %s/%s", grid, row_id)


def fetch_cell_history(grid, row_id=None, field=None, limit=200):
    """Newest-first history for a grid, optionally narrowed to a row/cell."""
    clauses = ["grid = %s"]
    params = [grid]
    if row_id:
        clauses.append("row_id = %s")
        params.append(str(row_id))
    if field:
        clauses.append("field = %s")
        params.append(field)
    params.append(max(1, min(int(limit or 200), 1000)))
    with get_db_cursor() as cursor:
        cursor.execute(
            f"""
            SELECT id, grid, row_id, field, old_value, new_value,
                   changed_by_user_id, changed_by_name, batch_id, source,
                   changed_at
            FROM cell_change_history
            WHERE {' AND '.join(clauses)}
            ORDER BY changed_at DESC, id DESC
            LIMIT %s
            """,
            tuple(params),
        )
        rows = cursor.fetchall() or []
    return [
        {
            "id": int(row["id"]),
            "grid": row["grid"],
            "rowId": row["row_id"],
            "field": row["field"],
            "oldValue": row.get("old_value"),
            "newValue": row.get("new_value"),
            "changedByUserId": row.get("changed_by_user_id"),
            "changedByName": row.get("changed_by_name"),
            "batchId": row.get("batch_id"),
            "source": row.get("source"),
            "changedAt": row["changed_at"].isoformat() if row.get("changed_at") else None,
        }
        for row in rows
    ]
