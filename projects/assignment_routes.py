"""Write endpoints of the Projects grid (see projects/assignments.py).

The list itself is ``GET /api/projects/shots?scope=active|all``.
"""

from flask import Blueprint, request

from access.routes import delete_enabled_for_user
from auth.middleware import token_required
from collab.presence import hub, safe_broadcast_row, safe_broadcast_rows_changed
from common.audit import write_activity_log
from common.cell_history import (
    GRID_PROJECTS,
    diff_values,
    new_batch_id,
    record_cell_changes,
)
from common.db_utils import get_user
from common.http import failure, success
from database.connection import get_db
from projects import assignments

project_assignments_bp = Blueprint("project_assignments", __name__)

# Above this many changed rows other grids reload instead of being sent rows.
_MAX_ROW_BROADCASTS = 25
_NOT_YOURS = "You are not allowed to modify this department"


class _Transaction:
    """One connection, committed when the block succeeds."""

    def __enter__(self):
        self.conn = get_db()
        try:
            self.conn.start_transaction()
            return self.conn.cursor(dictionary=True, buffered=True)
        except Exception:
            self.conn.close()
            raise

    def __exit__(self, exc_type, *_):
        try:
            self.conn.rollback() if exc_type else self.conn.commit()
        finally:
            self.conn.close()


def _target(entry):
    """(pm_row_id, assignment_id or None) of a request entry."""
    entry = entry if isinstance(entry, dict) else {}
    pm_row_id = entry.get("pmRowId") or entry.get("pm_row_id")
    assignment_id = entry.get("assignmentId") or entry.get("assignment_id")
    if not pm_row_id:
        raise assignments.AssignmentError("pmRowId is required")
    return str(pm_row_id), str(assignment_id) if assignment_id else None


def _open(cursor, user, entry):
    """Lock the entry's shot and check access. Returns its ids."""
    pm_row_id, assignment_id = _target(entry)
    shot = assignments.lock_shot(cursor, pm_row_id)
    current = next(
        (a for a in assignments.live_assignments(cursor, pm_row_id)
         if a["id"] == (assignment_id or assignments.first_id(pm_row_id))),
        {},
    )
    access = {
        "department": current.get("department") or shot["tasks"],
        "tasks": shot["tasks"],
    }
    if not assignments.can_edit(user, access):
        raise assignments.AssignmentError(_NOT_YOURS)
    return pm_row_id, assignment_id


def _by_id(rows):
    return {row["rowId"]: row for row in rows}


def _publish(before, after, user, batch_id, source):
    """History and live updates for the rows that changed."""
    old_rows = _by_id(before)
    changed = []
    for row in after:
        old = old_rows.get(row["rowId"], {})
        changes = diff_values(old, row, list(assignments.FIELDS))
        if changes:
            record_cell_changes(
                GRID_PROJECTS, row["rowId"], changes, user,
                batch_id=batch_id, source=source,
            )
        if old != row:
            changed.append(row)
    if len(changed) > _MAX_ROW_BROADCASTS:
        safe_broadcast_rows_changed(GRID_PROJECTS, user)
    else:
        for row in changed:
            safe_broadcast_row(GRID_PROJECTS, row["rowId"], row, user)


@project_assignments_bp.route("/assignments", methods=["PATCH"])
@token_required
def save_assignments(current_user_id):
    """Save edited cells; a shot's first edit creates its assignment.

    Body: {"rows": [{"pmRowId", "assignmentId" (null when none yet),
                     "updates": {field: value}}], "source", "batchId"}
    or a single cell: {"pm_row_id", "assignment_id", "field", "value"}.

    Cells are checked one by one: a bad or locked cell is listed in
    ``cellErrors`` and the others are still saved. ``rows`` holds the new state
    of every row of the edited shots (the mandays total covers them all).
    """
    user = get_user(current_user_id)
    data = request.get_json(silent=True) or {}
    entries = data.get("rows")
    if entries is None and data.get("field"):
        entries = [{**data, "updates": {data["field"]: data.get("value")}}]
    if not isinstance(entries, list) or not entries:
        return failure("rows are required", 400)

    errors = []
    touched = {}
    with _Transaction() as cursor:
        before = []
        # One lock order for every request, so two big pastes can't deadlock.
        for entry in sorted(
            entries,
            key=lambda e: str((e.get("pmRowId") or e.get("pm_row_id") or ""))
            if isinstance(e, dict) else "",
        ):
            row_id = None
            updates = entry.get("updates") if isinstance(entry, dict) else None
            updates = updates if isinstance(updates, dict) else {}
            try:
                pm_row_id, assignment_id = _target(entry)
                row_id = assignment_id or assignments.first_id(pm_row_id)
                _open(cursor, user, entry)
                if pm_row_id not in touched:
                    before += assignments.rows_of(cursor, [pm_row_id])
                values = {}
                for field, raw in updates.items():
                    problem = None
                    if field not in assignments.FIELDS:
                        problem = "is read-only here. Edit it in Production Management"
                    else:
                        editor = hub.blocked_by_other(
                            GRID_PROJECTS, row_id, field, current_user_id
                        )
                        if editor:
                            problem = f"{editor} is editing this cell"
                    if problem is None:
                        try:
                            values[field] = assignments.clean_value(field, raw)
                        except assignments.AssignmentError as e:
                            problem = str(e)
                    if problem:
                        errors.append({"rowId": row_id, "field": field, "error": problem})
                if values:
                    saved = assignments.resolve(
                        cursor, pm_row_id, assignment_id, current_user_id
                    )
                    assignments.save_fields(cursor, saved["id"], values)
                    touched[pm_row_id] = saved["id"]
            except assignments.AssignmentError as e:
                errors += [
                    {"rowId": row_id, "field": field, "error": str(e)}
                    for field in updates or [None]
                ]
        after = assignments.rows_of(cursor, list(touched))

    if touched:
        _publish(
            before, after, user, data.get("batchId") or new_batch_id(), data.get("source")
        )
        write_activity_log(
            current_user_id, "Projects", "UPDATE", "Shot Assignment",
            ",".join(touched)[:100], {"shots": len(touched)},
        )
    return success({
        "rows": after,
        "cellErrors": errors,
        "updated": len(touched),
        # For the single-cell form: the (possibly new) assignment.
        "assignmentId": next(iter(touched.values())) if len(touched) == 1 else None,
    })


@project_assignments_bp.route("/assignments/duplicate", methods=["POST"])
@token_required
def duplicate_assignment(current_user_id):
    """Add a row for another artist below this one.
    Body: {"pmRowId", "assignmentId"}."""
    user = get_user(current_user_id)
    try:
        with _Transaction() as cursor:
            pm_row_id, assignment_id = _open(
                cursor, user, request.get_json(silent=True) or {}
            )
            new_id = assignments.duplicate(
                cursor, pm_row_id, assignment_id, current_user_id
            )
            rows = assignments.rows_of(cursor, [pm_row_id])
    except assignments.AssignmentError as e:
        return failure(f"{e}.", 403 if str(e) == _NOT_YOURS else 409)
    write_activity_log(
        current_user_id, "Projects", "CREATE", "Shot Assignment", new_id,
        {"pmRowId": pm_row_id},
    )
    safe_broadcast_rows_changed(GRID_PROJECTS, user)
    return success({"assignmentId": new_id, "pmRowId": pm_row_id, "rows": rows}, 201)


def _for_each(user, action):
    """Run ``action(cursor, pm_row_id, assignment_id)`` for every body item.
    Returns (done, [{rowId, error}], rows before, rows after)."""
    items = (request.get_json(silent=True) or {}).get("items")
    if not isinstance(items, list) or not items:
        raise assignments.AssignmentError("items (list) is required")
    done, errors, before, after = [], [], [], []
    shots = []
    with _Transaction() as cursor:
        for item in sorted(items, key=lambda i: str(_target(i)[0])):
            pm_row_id, assignment_id = _target(item)
            try:
                _open(cursor, user, item)
                if pm_row_id not in shots:
                    shots.append(pm_row_id)
                    before += assignments.rows_of(cursor, [pm_row_id])
                action(cursor, pm_row_id, assignment_id)
                done.append(pm_row_id)
            except assignments.AssignmentError as e:
                errors.append({
                    "rowId": assignment_id or assignments.first_id(pm_row_id),
                    "error": str(e),
                })
        after = assignments.rows_of(cursor, shots)
    return done, errors, before, after


@project_assignments_bp.route("/assignments/delete", methods=["POST"])
@token_required
def delete_assignments(current_user_id):
    """Remove artist rows. Body: {"items": [{"pmRowId", "assignmentId"}]}.

    Only the assignment goes; the Production shot always stays. A shot's only
    row is skipped and reported in ``errors``."""
    user = get_user(current_user_id)
    if not delete_enabled_for_user(user):
        return failure("Access denied: delete is disabled for your department.", 403)
    try:
        done, errors, _, after = _for_each(user, assignments.remove)
    except assignments.AssignmentError as e:
        return failure(f"{e}.", 400)
    if done:
        write_activity_log(
            current_user_id, "Projects", "DELETE", "Shot Assignment",
            ",".join(done)[:100], {"deleted": len(done), "skipped": len(errors)},
        )
        safe_broadcast_rows_changed(GRID_PROJECTS, user)
    return success({"deleted": len(done), "errors": errors, "rows": after})


@project_assignments_bp.route("/assignments/clear", methods=["POST"])
@token_required
def clear_assignments(current_user_id):
    """Blank the eleven Projects fields of rows, keeping the rows.
    Body: {"items": [{"pmRowId", "assignmentId"}]}."""
    user = get_user(current_user_id)

    def clear(cursor, pm_row_id, assignment_id):
        if not assignments.live_assignments(cursor, pm_row_id):
            return  # nothing entered yet
        row = assignments.resolve(cursor, pm_row_id, assignment_id, current_user_id)
        assignments.save_fields(cursor, row["id"], dict.fromkeys(assignments.FIELDS))

    try:
        done, errors, before, after = _for_each(user, clear)
    except assignments.AssignmentError as e:
        return failure(f"{e}.", 400)
    if done:
        _publish(before, after, user, new_batch_id(), "clear")
        write_activity_log(
            current_user_id, "Projects", "UPDATE", "Shot Assignment",
            ",".join(done)[:100], {"cleared": len(done)},
        )
    return success({"cleared": len(done), "errors": errors, "rows": after})
