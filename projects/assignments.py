"""Projects grid: Production rows joined with their artist assignments.

A Projects row is a live ``production_grid`` row plus one
``project_shot_assignments`` row:

* S.No, Co-ordinator, Client, Show, Shot ID and Frames come from Production on
  every read. They are never copied and cannot be edited here.
* The eleven fields in :data:`FIELDS` belong to the assignment. A shot has one
  assignment per artist.
* A shot nobody has edited yet has no assignment. It is listed anyway, with
  blank fields, and its first edit creates the assignment.

``rowId`` is what the grid, cell locks and history use for a row. The first
assignment's id is derived from the production row (:func:`first_id`), so the
``rowId`` of an untouched shot stays the same once its assignment is created,
and two people making the first edit at once share one assignment.

Writers run in the caller's transaction and lock the production row first.
"""

import uuid

from common.constants import BROAD_ACCESS_ROLES, PROJECT_LISTING_STATUSES
from common.db_utils import run_query, to_iso, to_sql_date
from production.grid_filters import (
    department_matches,
    repair_stored_month_day,
    title_case_tasks,
)

# API key -> column of every field that is edited in Projects.
FIELDS = {
    "artistName": "artist_name",
    "levelOfShot": "level_of_shot",
    "startingDate": "starting_date",
    "completeDate": "complete_date",
    "mandays": "mandays",
    "comments": "comments",
    "complexity": "complexity",
    "department": "department",
    "support": "support",
    "status": "status",
    "uploadedOn": "uploaded_on",
}
_DATE_FIELDS = {"startingDate", "completeDate", "uploadedOn"}
_TASK_FIELDS = {"department", "support"}
_MAX_LENGTH = {"artistName": 150, "comments": 20000}
_DEFAULT_MAX_LENGTH = 120
_MAX_MANDAYS = 99999

# What a duplicated row keeps; everything else starts blank for the new artist.
_CARRIED_OVER = ("level_of_shot", "complexity", "department", "support")
NEW_ROW_STATUS = "Assigned"

_ID_NAMESPACE = uuid.UUID("6f0e0f55-6a0c-4a6f-9a39-3b0b6a1c2d20")


class AssignmentError(Exception):
    """A refused change, with a message for the user."""


def first_id(pm_row_id):
    return str(uuid.uuid5(_ID_NAMESPACE, str(pm_row_id)))


# ─── Reading ──────────────────────────────────────────────────────────────────

_SELECT = """
    SELECT pm.grid_id AS pm_row_id, pm.s_no, pm.coordinator, pm.client_name,
           pm.show_name, pm.shot_code, pm.frames, pm.tasks, pm.eta,
           pm.status AS client_status, pm.review_notes, pm.package_id,
           p.package_name, p.received_date AS package_received_date,
           pa.id AS assignment_id, pa.assignment_order,
           pa.artist_name, pa.level_of_shot, pa.starting_date,
           pa.complete_date, pa.mandays, pa.comments, pa.complexity,
           pa.department, pa.support, pa.status, pa.uploaded_on,
           COALESCE(t.total_mandays, 0) AS shot_mandays,
           COALESCE(t.assignment_count, 0) AS assignment_count
    FROM production_grid pm
    LEFT JOIN production_packages p ON p.id = pm.package_id
    LEFT JOIN project_shot_assignments pa
           ON pa.pm_row_id = pm.grid_id AND pa.deleted_at IS NULL
    LEFT JOIN (
        SELECT pm_row_id, SUM(mandays) AS total_mandays,
               COUNT(*) AS assignment_count
        FROM project_shot_assignments
        WHERE deleted_at IS NULL
        GROUP BY pm_row_id
    ) t ON t.pm_row_id = pm.grid_id
"""

_ORDER = """
    ORDER BY pm.package_id IS NULL, pm.package_id, pm.s_no,
             COALESCE(pa.assignment_order, 1), pa.created_at, pa.id
"""


def _number(value):
    return None if value is None else float(value)


def row_to_json(row):
    department = row.get("department") or row.get("tasks")
    return {
        "rowId": row.get("assignment_id") or first_id(row["pm_row_id"]),
        "assignmentId": row.get("assignment_id"),
        "pmRowId": row["pm_row_id"],
        "assignmentOrder": int(row.get("assignment_order") or 1),
        "assignmentCount": max(int(row.get("assignment_count") or 0), 1),
        "shotMandays": float(row.get("shot_mandays") or 0),
        # Live from Production, read-only here.
        "packageId": row.get("package_id"),
        "packageName": row.get("package_name"),
        "packageReceivedDate": to_iso(row.get("package_received_date")),
        "sNo": row.get("s_no"),
        "coordinator": row.get("coordinator"),
        "client": row.get("client_name"),
        "show": row.get("show_name"),
        "shotCode": row.get("shot_code"),
        "frames": row.get("frames"),
        "tasks": title_case_tasks(row.get("tasks")),
        "clientStatus": row.get("client_status"),
        "reviewNotes": row.get("review_notes"),
        "eta": to_iso(repair_stored_month_day(row.get("eta"))),
        # Owned by Projects.
        "artistName": row.get("artist_name"),
        "levelOfShot": row.get("level_of_shot"),
        "startingDate": to_iso(row.get("starting_date")),
        "completeDate": to_iso(row.get("complete_date")),
        "mandays": _number(row.get("mandays")),
        "comments": row.get("comments"),
        "complexity": row.get("complexity"),
        "department": title_case_tasks(department),
        "support": row.get("support"),
        "status": row.get("status"),
        "uploadedOn": to_iso(row.get("uploaded_on")),
    }


def can_edit(user, row):
    """Broad-access roles edit every row, others the rows of their own
    department: either the assignment's or the shot's Production task."""
    if not user:
        return False
    if user["role"] in BROAD_ACCESS_ROLES:
        return True
    own = user.get("department") or ""
    return bool(own) and any(
        department_matches(row.get(key), own) for key in ("department", "tasks")
    )


def list_rows(scope="active", status="", client="", show="", department="",
              own_department=None):
    """Projects rows in package order.

    ``scope="active"`` keeps shots whose Client Status is WIP or waiting for
    approval; the team also notes "Awaiting approval" in Review Notes, so that
    counts too. ``scope="all"`` lists every Production shot.
    ``own_department`` limits the list to one department's rows.
    """
    clauses, params = [], []
    if scope == "active":
        marks = ", ".join(["%s"] * len(PROJECT_LISTING_STATUSES))
        clauses.append(
            f"(LOWER(TRIM(pm.status)) IN ({marks}) "
            "OR LOWER(pm.review_notes) LIKE %s OR LOWER(pm.review_notes) LIKE %s)"
        )
        params += [*PROJECT_LISTING_STATUSES, "%awaiting approval%", "%waiting for approval%"]
    for column, value in (
        ("pm.status", status), ("pm.client_name", client), ("pm.show_name", show)
    ):
        if (value or "").strip():
            clauses.append(f"LOWER(TRIM({column})) = %s")
            params.append(value.strip().lower())
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = run_query(_SELECT + where + _ORDER, tuple(params), fetch_all=True) or []
    result = [row_to_json(r) for r in rows]
    if department:
        wanted = [d.strip() for d in department.split(",") if d.strip()]
        result = [
            r for r in result
            if any(department_matches(r["department"], d) for d in wanted)
        ]
    if own_department:
        result = [
            r for r in result
            if department_matches(r["department"], own_department)
            or department_matches(r["tasks"], own_department)
        ]
    return result


def rows_of(cursor, pm_row_ids):
    """Current JSON of every row of these shots, in grid order."""
    if not pm_row_ids:
        return []
    marks = ", ".join(["%s"] * len(pm_row_ids))
    cursor.execute(
        f"{_SELECT} WHERE pm.grid_id IN ({marks}) {_ORDER}", tuple(pm_row_ids)
    )
    return [row_to_json(r) for r in cursor.fetchall() or []]


# ─── Writing ──────────────────────────────────────────────────────────────────

def clean_value(field, value):
    """Validate one cell. Returns the SQL value or raises AssignmentError."""
    text = "" if value is None else str(value).strip()
    if text in ("", "-", "—"):
        return None
    if field in _DATE_FIELDS:
        iso = to_sql_date(text)
        if iso is None:
            raise AssignmentError(f"'{text}' is not a valid date")
        return iso
    if field == "mandays":
        try:
            number = float(text.replace(",", ""))
        except ValueError:
            raise AssignmentError(f"'{text}' is not a number")
        if not 0 <= number <= _MAX_MANDAYS:  # also refuses NaN / infinity
            raise AssignmentError(f"must be between 0 and {_MAX_MANDAYS}")
        return round(number, 2)
    limit = _MAX_LENGTH.get(field, _DEFAULT_MAX_LENGTH)
    if len(text) > limit:
        raise AssignmentError(f"must be {limit} characters or fewer")
    return title_case_tasks(text) if field in _TASK_FIELDS else text


def lock_shot(cursor, pm_row_id):
    """Lock the production row: serialises every change to its assignments."""
    cursor.execute(
        "SELECT grid_id, tasks FROM production_grid WHERE grid_id = %s FOR UPDATE",
        (pm_row_id,),
    )
    row = cursor.fetchone()
    if not row:
        raise AssignmentError("This shot no longer exists in Production")
    return row


def live_assignments(cursor, pm_row_id):
    """The shot's assignments in display order (lock the shot first)."""
    cursor.execute(
        "SELECT * FROM project_shot_assignments "
        "WHERE pm_row_id = %s AND deleted_at IS NULL "
        "ORDER BY assignment_order, created_at, id FOR UPDATE",
        (pm_row_id,),
    )
    return cursor.fetchall() or []


def resolve(cursor, pm_row_id, assignment_id, user_id):
    """The assignment an edit is for, created when the shot has none yet.

    ``assignment_id`` is None for a shot that had no assignment when the grid
    loaded; someone else may have created it since, so that one is reused.
    """
    live = live_assignments(cursor, pm_row_id)
    wanted = assignment_id or first_id(pm_row_id)
    found = next((a for a in live if a["id"] == wanted), None)
    if found:
        return found
    if live or (assignment_id and assignment_id != first_id(pm_row_id)):
        raise AssignmentError("This row was removed by someone else. Refresh the grid")
    blanks = ", ".join(f"{column} = NULL" for column in FIELDS.values())
    cursor.execute(
        "INSERT INTO project_shot_assignments "
        "(id, pm_row_id, assignment_order, created_by) VALUES (%s, %s, 1, %s) "
        f"ON DUPLICATE KEY UPDATE deleted_at = NULL, assignment_order = 1, {blanks}",
        (wanted, pm_row_id, user_id),
    )
    return live_assignments(cursor, pm_row_id)[0]


def save_fields(cursor, assignment_id, values):
    """``values``: {API key: cleaned SQL value}."""
    if not values:
        return
    sets = ", ".join(f"{FIELDS[key]} = %s" for key in values)
    cursor.execute(
        f"UPDATE project_shot_assignments SET {sets} WHERE id = %s",
        (*values.values(), assignment_id),
    )


def duplicate(cursor, pm_row_id, assignment_id, user_id):
    """Add a row for another artist directly below this one; returns its id."""
    source = resolve(cursor, pm_row_id, assignment_id, user_id)
    order = int(source["assignment_order"])
    cursor.execute(
        "UPDATE project_shot_assignments SET assignment_order = assignment_order + 1 "
        "WHERE pm_row_id = %s AND assignment_order > %s",
        (pm_row_id, order),
    )
    new_id = str(uuid.uuid4())
    columns = ", ".join(_CARRIED_OVER)
    marks = ", ".join(["%s"] * len(_CARRIED_OVER))
    cursor.execute(
        "INSERT INTO project_shot_assignments "
        f"(id, pm_row_id, assignment_order, status, created_by, {columns}) "
        f"VALUES (%s, %s, %s, %s, %s, {marks})",
        (new_id, pm_row_id, order + 1, NEW_ROW_STATUS, user_id,
         *[source[column] for column in _CARRIED_OVER]),
    )
    return new_id


def remove(cursor, pm_row_id, assignment_id):
    """Soft-delete one assignment. The last one is refused: every shot keeps a
    row in Projects, and the production row itself is never touched."""
    live = live_assignments(cursor, pm_row_id)
    if len(live) <= 1:
        raise AssignmentError(
            "This is the shot's only row. Use Clear assignment instead"
        )
    if not any(a["id"] == assignment_id for a in live):
        raise AssignmentError("This row was already removed")
    cursor.execute(
        "UPDATE project_shot_assignments SET deleted_at = CURRENT_TIMESTAMP "
        "WHERE id = %s",
        (assignment_id,),
    )
