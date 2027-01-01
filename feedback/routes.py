"""Feedback routes.

Client feedback is every Production Management row whose Review Notes say
"Client feedback", plus the entries added on the Feedback page itself (kept on
``shots``). Authorized users can update the feedback text and the status.
When status changes, concerned teams are notified.
"""

from flask import Blueprint, request

from auth.middleware import token_required
from access.routes import menu_granted_for_user
from common.audit import write_activity_log
from common.constants import BROAD_ACCESS_ROLES, SHOT_STATUSES
from common.cell_history import (
    GRID_PRODUCTION,
    GRID_PROJECTS,
    diff_values,
    record_cell_changes,
)
from common.db_utils import create_notification, get_user, run_query, to_iso
from common.http import failure, success
from common.options_store import effective_pipeline_departments
from common.serializers import SHOT_SELECT, shot_to_json
from collab.presence import safe_broadcast_rows_changed
from production.grid_filters import (
    department_matches,
    normalize_grid_tasks,
    repair_stored_month_day,
    title_case_tasks,
)

feedback_bp = Blueprint("feedback", __name__)


# Review Notes that mark a production row as client feedback.
FEEDBACK_NOTE = "client feedback"

_PRODUCTION_SELECT = """
    SELECT g.grid_id, g.client_name, g.show_name, g.shot_code, g.tasks,
           g.status, g.review_notes, g.coordinator, g.frames, g.eta,
           g.shot_mandays, a.artists
    FROM production_grid g
    LEFT JOIN (
        SELECT pm_row_id,
               GROUP_CONCAT(artist_name ORDER BY assignment_order SEPARATOR ', ')
                   AS artists
        FROM project_shot_assignments
        WHERE deleted_at IS NULL AND TRIM(COALESCE(artist_name, '')) <> ''
        GROUP BY pm_row_id
    ) a ON a.pm_row_id = g.grid_id
"""


def _production_to_json(row):
    """A production row in the shape of ``shot_to_json``. Its review /
    artist workflow fields don't exist in Production, so they are None."""
    department = title_case_tasks(row.get("tasks")) or ""
    return {
        "source": "production",
        "shotId": row["grid_id"],
        "showName": row.get("show_name"),
        "clientName": row.get("client_name"),
        "department": department,
        "departments": [d.strip() for d in department.split(",") if d.strip()],
        "shotCode": row.get("shot_code") or "",
        "totalFrames": row.get("frames"),
        "status": row.get("status") or "",
        "clientFeedback": row.get("review_notes"),
        "coordinator": row.get("coordinator"),
        "clientEta": to_iso(repair_stored_month_day(row.get("eta"))),
        "mandays": float(row.get("shot_mandays") or 0),
        "artistName": row.get("artists"),
        "artistStatus": "",
        "supervisorStatus": None,
    }


def _production_feedback(user, department, client, show, status):
    """Production rows with client feedback, in grid order."""
    clauses, params = ["LOWER(g.review_notes) LIKE %s"], [f"%{FEEDBACK_NOTE}%"]
    for column, value in (
        ("g.client_name", client), ("g.show_name", show), ("g.status", status)
    ):
        if value:
            clauses.append(f"LOWER(TRIM({column})) = %s")
            params.append(value.strip().lower())
    rows = run_query(
        _PRODUCTION_SELECT + " WHERE " + " AND ".join(clauses)
        + " ORDER BY g.package_id DESC, g.s_no, g.grid_id",
        tuple(params),
        fetch_all=True,
    ) or []
    if department:
        wanted = [d.strip() for d in department.split(",") if d.strip()]
    elif user["role"] in BROAD_ACCESS_ROLES or menu_granted_for_user(user, "/feedback"):
        wanted = None  # every row, also those without a known task
    else:
        wanted = [user["department"]]
    return [
        _production_to_json(r) for r in rows
        if wanted is None or any(department_matches(r.get("tasks"), d) for d in wanted)
    ]


def _accessible_departments(user):
    if not user:
        return []
    if user["role"] in BROAD_ACCESS_ROLES:
        return effective_pipeline_departments()
    # Users granted the Feedback menu in the Access Provider matrix may view
    # every department, same as broad-access roles.
    if menu_granted_for_user(user, "/feedback"):
        return effective_pipeline_departments()
    return [user["department"]] if user["department"] in effective_pipeline_departments() else []


def _can_access(user, department):
    if not user:
        return False
    if user["role"] in BROAD_ACCESS_ROLES:
        return True
    if menu_granted_for_user(user, "/feedback"):
        return True
    # department may be a comma-separated list (multi-department shot).
    depts = [d.strip() for d in (department or "").split(",") if d.strip()]
    return user["department"] in depts


def _notify_concern_team(shot, current_user_id, message):
    recipients = set()

    artist_id = shot.get("artist_id")
    if artist_id:
        recipients.add(artist_id)

    dept_parts = [d.strip() for d in (shot.get("department") or "").split(",") if d.strip()]
    if dept_parts:
        placeholders = ", ".join(["%s"] * len(dept_parts))
        dept_rows = run_query(
            f"""
            SELECT user_id FROM user_details
            WHERE department IN ({placeholders}) AND role IN ('Supervisor', 'Team Lead') AND status = 'Active'
            """,
            tuple(dept_parts),
            fetch_all=True,
        ) or []
        for row in dept_rows:
            recipients.add(row["user_id"])

    broad_rows = run_query(
        """
        SELECT user_id FROM user_details
        WHERE role IN ('Admin', 'Production', 'Management') AND status = 'Active'
        """,
        fetch_all=True,
    ) or []
    for row in broad_rows:
        recipients.add(row["user_id"])

    if current_user_id:
        recipients.discard(current_user_id)

    for user_id in recipients:
        create_notification(message, "Status Updated", user_id)


@feedback_bp.route("/client", methods=["GET"])
@token_required
def list_client_feedback(current_user_id):
    user = get_user(current_user_id)
    allowed_departments = _accessible_departments(user)
    if not allowed_departments:
        return failure("You do not have access to any department.", 403)

    department = request.args.get("department")
    client_id = request.args.get("clientId")
    show_id = request.args.get("showId")
    status = request.args.get("status")
    # Names, for production rows: they have no client / show ids.
    client_name = (request.args.get("client") or "").strip()
    show_name = (request.args.get("show") or "").strip()

    clauses = ["COALESCE(s.client_feedback, '') <> ''"]
    params = []

    if department:
        requested = [d.strip() for d in department.split(",") if d.strip()]
        if not requested or any(d not in allowed_departments for d in requested):
            return failure("You are not allowed to access this department.", 403)
        dept_clause = " OR ".join(["FIND_IN_SET(%s, s.department)"] * len(requested))
        clauses.append(f"({dept_clause})")
        params.extend(requested)
    else:
        dept_clause = " OR ".join(["FIND_IN_SET(%s, s.department)"] * len(allowed_departments))
        clauses.append(f"({dept_clause})")
        params.extend(allowed_departments)

    if client_id:
        clauses.append("sh.client_id = %s")
        params.append(client_id)
    if show_id:
        clauses.append("s.show_id = %s")
        params.append(show_id)
    if client_name:
        clauses.append("LOWER(c.client_name) = %s")
        params.append(client_name.lower())
    if show_name:
        clauses.append("LOWER(sh.show_name) = %s")
        params.append(show_name.lower())
    if status:
        clauses.append("s.status = %s")
        params.append(status)

    where = " WHERE " + " AND ".join(clauses)
    rows = run_query(
        SHOT_SELECT + where + " ORDER BY s.department, sh.show_name, s.shot_code",
        tuple(params),
        fetch_all=True,
    ) or []
    if client_id and not client_name:
        found = run_query(
            "SELECT client_name FROM clients WHERE client_id = %s", (client_id,), fetch_one=True
        )
        client_name = (found or {}).get("client_name") or client_id
    if show_id and not show_name:
        found = run_query(
            "SELECT show_name FROM shows WHERE show_id = %s", (show_id,), fetch_one=True
        )
        show_name = (found or {}).get("show_name") or show_id
    production = _production_feedback(user, department, client_name, show_name, status)
    return success({
        "feedbacks": production
        + [{**shot_to_json(row), "source": "feedback"} for row in rows]
    })


def _update_production_feedback(user, grid_id, data):
    """Save Status / Review Notes of a production row from the Feedback page."""
    def load():
        return run_query(
            _PRODUCTION_SELECT + " WHERE g.grid_id = %s", (grid_id,), fetch_one=True
        )

    row = load()
    if not row:
        return failure("Shot not found", 404)
    departments = normalize_grid_tasks(row.get("tasks"))
    if not _can_access(user, departments):
        return failure("You are not allowed to modify this department.", 403)
    if "status" not in data and "clientFeedback" not in data:
        return failure("No fields to update.", 400)

    old = {"status": row.get("status") or "", "reviewNotes": row.get("review_notes") or ""}
    new = dict(old)
    if data.get("status") is not None:
        new["status"] = str(data["status"]).strip()
        # The sheet's own spelling may stay, but a new status must be known.
        if new["status"] != old["status"] and new["status"] not in SHOT_STATUSES:
            return failure("Invalid status.", 400)
    if "clientFeedback" in data:
        new["reviewNotes"] = str(data["clientFeedback"] or "").strip()

    changes = diff_values(old, new, list(new))
    if changes:
        run_query(
            "UPDATE production_grid SET status = %s, review_notes = %s WHERE grid_id = %s",
            (new["status"] or None, new["reviewNotes"] or None, grid_id),
        )
        record_cell_changes(GRID_PRODUCTION, grid_id, changes, user)
        write_activity_log(
            user["user_id"], "Feedback", "UPDATE", "Client Feedback", grid_id,
            {field: value for field, _, value in changes},
        )
        for grid in (GRID_PRODUCTION, GRID_PROJECTS):
            safe_broadcast_rows_changed(grid)
    status_changed = new["status"] != old["status"]
    if status_changed:
        _notify_concern_team(
            {"department": departments},
            user["user_id"],
            f"{user['name']} changed shot {row.get('shot_code')} status to '{new['status']}'.",
        )
    return success({"shot": _production_to_json(load()), "statusChanged": status_changed})


@feedback_bp.route("/shots/<shot_id>", methods=["PATCH"])
@token_required
def update_feedback(current_user_id, shot_id):
    if shot_id.startswith("GRID"):  # a Production Management row
        return _update_production_feedback(
            get_user(current_user_id), shot_id, request.get_json(silent=True) or {}
        )
    existing = run_query(
        "SELECT shot_id, department, shot_code, status, artist_id FROM shots WHERE shot_id = %s",
        (shot_id,),
        fetch_one=True,
    )
    if not existing:
        return failure("Shot not found", 404)

    user = get_user(current_user_id)
    if not _can_access(user, existing["department"]):
        return failure("You are not allowed to modify this department.", 403)

    data = request.get_json(silent=True) or {}
    sets = []
    params = []

    status_changed = False
    new_status = data.get("status")
    if new_status is not None:
        if new_status not in SHOT_STATUSES:
            return failure("Invalid status.", 400)
        sets.append("status = %s")
        params.append(new_status)
        status_changed = new_status != existing["status"]

    if "clientFeedback" in data:
        sets.append("client_feedback = %s")
        params.append(data.get("clientFeedback"))

    if not sets:
        return failure("No fields to update.", 400)

    params.append(shot_id)
    run_query(f"UPDATE shots SET {', '.join(sets)} WHERE shot_id = %s", tuple(params))

    changes = {}
    if new_status is not None:
        changes["status"] = new_status
    if "clientFeedback" in data:
        changes["clientFeedback"] = data.get("clientFeedback")
    write_activity_log(
        current_user_id,
        "Feedback",
        "UPDATE",
        "Client Feedback",
        shot_id,
        changes,
    )

    if status_changed:
        actor_name = user["name"] if user else "A team member"
        _notify_concern_team(
            existing,
            current_user_id,
            f"{actor_name} changed shot {existing['shot_code']} status to '{new_status}'.",
        )

    row = run_query(SHOT_SELECT + " WHERE s.shot_id = %s", (shot_id,), fetch_one=True)
    return success({"shot": shot_to_json(row), "statusChanged": status_changed})
