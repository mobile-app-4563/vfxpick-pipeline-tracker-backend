"""Active Shows routes (the module was called Bidding).

The ``/api/bidding`` prefix, the ``/bidding`` menu key and the bid endpoints
keep their names: stored permissions and existing clients depend on them.

Lists the shows in progress (see active_shows.py) and manages supervisor bids, client bids, and artist bids on shots.
Tracks bidding workflow: pending → approved → rejected.
"""

from flask import Blueprint, request

from auth.middleware import token_required
from access.routes import menu_granted_for_user
from bidding import active_shows
from common.audit import write_activity_log
from common.db_utils import get_user, run_query
from common.http import failure, success
from common.serializers import SHOT_SELECT, shot_to_json

bidding_bp = Blueprint("bidding", __name__)


def _can_access(user, department):
    """Check if user can access a department (may be a comma-separated list)."""
    from common.constants import BROAD_ACCESS_ROLES

    if not user:
        return False
    if user["role"] in BROAD_ACCESS_ROLES:
        return True
    # Users granted the Active Shows menu in the Access Provider matrix may work
    # with any department, same as broad-access roles.
    if menu_granted_for_user(user, "/bidding"):
        return True
    depts = [d.strip() for d in (department or "").split(",") if d.strip()]
    return user["department"] in depts


def _to_float(value, default=0.0):
    """Convert value to float, return default if invalid."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# Upper bound for one page of Active Shows.
_ACTIVE_SHOWS_MAX_PAGE = 500


@bidding_bp.route("/active-shows", methods=["GET"])
@token_required
def list_active_shows(current_user_id):
    """Shows whose Client Status is WIP, one row per Client + Show + Pkg.

    Query params (all optional): ``search``, ``client``, ``task``, ``limit``
    (omitted = all rows) and ``offset``. ``summary`` and ``total`` cover every
    row that passes the filters, not only the returned page.
    """
    from common.constants import BROAD_ACCESS_ROLES

    user = get_user(current_user_id)
    if not user or (
        user["role"] not in BROAD_ACCESS_ROLES
        and not menu_granted_for_user(user, "/bidding")
    ):
        return failure("You are not allowed to view active shows.", 403)

    limit = request.args.get("limit", type=int)
    offset = max(request.args.get("offset", type=int, default=0), 0)
    if limit is not None:
        limit = min(max(limit, 1), _ACTIVE_SHOWS_MAX_PAGE)

    try:
        groups = active_shows.group_rows(active_shows.fetch_wip_rows())
        filtered = active_shows.filter_groups(
            groups,
            search=request.args.get("search", ""),
            client=request.args.get("client", ""),
            task=request.args.get("task", ""),
        )
        page = filtered[offset:] if limit is None else filtered[offset:offset + limit]
        return success(
            {
                "rows": [
                    {
                        "sNo": offset + index,
                        **{k: v for k, v in row.items() if k != "departments"},
                    }
                    for index, row in enumerate(page, start=1)
                ],
                "total": len(filtered),
                "offset": offset,
                "limit": limit,
                "hasMore": offset + len(page) < len(filtered),
                "summary": active_shows.summarize(filtered),
                "departments": active_shows.summarize_departments(filtered),
                "options": active_shows.filter_options(groups),
            }
        )
    except Exception as e:
        return failure(f"Failed to fetch active shows: {e}", 500)


@bidding_bp.route("/pending", methods=["GET"])
@token_required
def list_pending_bids(current_user_id):
    """List all shots with incomplete bids (supervisor_bid=0 or client_bid=0).
    
    Optional query params:
    - department: Filter by department
    - status: Filter by shot status
    """
    user = get_user(current_user_id)
    department = request.args.get("department")
    status = request.args.get("status")

    query = SHOT_SELECT + " WHERE (s.supervisor_bid = 0 OR s.client_bid = 0)"
    params = []

    # Department filter with access control
    if department:
        if not _can_access(user, department):
            return failure("You are not allowed to access this department.", 403)
        dept_parts = [d.strip() for d in department.split(",") if d.strip()]
        dept_clause = " OR ".join(["FIND_IN_SET(%s, s.department)"] * len(dept_parts))
        query += f" AND ({dept_clause})"
        params.extend(dept_parts)
    else:
        # If no department specified, restrict to accessible departments
        from common.constants import BROAD_ACCESS_ROLES

        if user["role"] not in BROAD_ACCESS_ROLES and not menu_granted_for_user(user, "/bidding"):
            query += " AND FIND_IN_SET(%s, s.department)"
            params.append(user["department"])

    # Status filter
    if status:
        query += " AND s.status = %s"
        params.append(status)

    query += " ORDER BY s.due_date ASC, s.department"

    rows = run_query(query, tuple(params), fetch_all=True) or []
    return success({"pendingBids": [shot_to_json(r) for r in rows]})


@bidding_bp.route("/grid-pending", methods=["GET"])
@token_required
def list_grid_pending_bids(current_user_id):
    """List production-grid shots whose status is 'Bidding'.

    These come from the Production Management grid (JAN-DEC status column)
    so they live in the production_grid table, not the `shots` table.
    """
    from common.db_utils import to_iso

    rows = run_query(
        """
        SELECT grid_id, coordinator, month, shots_received_date, client_for_ref,
               client_name, show_name, wip_eta, eta, shot_code, frames, tasks,
               review_notes, status, delivered_on, work_station, shot_mandays,
               approved_client_md, fl_eta, fl_mandays
        FROM production_grid
        WHERE LOWER(TRIM(status)) = 'bidding'
        ORDER BY created_at ASC
        """,
        fetch_all=True,
    ) or []

    grid = []
    for idx, row in enumerate(rows):
        grid.append(
            {
                "sNo": idx + 1,
                "shotId": row.get("grid_id"),
                "coordinator": row.get("coordinator"),
                "month": row.get("month"),
                "shotsReceivedDate": to_iso(row.get("shots_received_date")),
                "clientForRef": row.get("client_for_ref"),
                "client": row.get("client_name"),
                "show": row.get("show_name"),
                "wipEta": to_iso(row.get("wip_eta")),
                "eta": to_iso(row.get("eta")),
                "shotCode": row.get("shot_code"),
                "frames": row.get("frames"),
                "tasks": row.get("tasks"),
                "reviewNotes": row.get("review_notes"),
                "status": row.get("status"),
                "deliveredOn": to_iso(row.get("delivered_on")),
                "workStation": row.get("work_station"),
                "shotMandays": (
                    float(row["shot_mandays"])
                    if row.get("shot_mandays") is not None
                    else 0.0
                ),
                "approvedClientMd": (
                    float(row["approved_client_md"])
                    if row.get("approved_client_md") is not None
                    else 0.0
                ),
                "flEta": to_iso(row.get("fl_eta")),
                "flMandays": (
                    float(row["fl_mandays"])
                    if row.get("fl_mandays") is not None
                    else 0.0
                ),
            }
        )

    return success({"gridBids": grid, "total": len(grid)})


@bidding_bp.route("/shot/<shot_id>", methods=["GET"])
@token_required
def get_shot_bids(current_user_id, shot_id):
    """Get bidding details for a specific shot."""
    existing = run_query(
        "SELECT department FROM shots WHERE shot_id = %s", (shot_id,), fetch_one=True
    )
    if not existing:
        return failure("Shot not found", 404)

    user = get_user(current_user_id)
    if not _can_access(user, existing["department"]):
        return failure("You are not allowed to access this shot.", 403)

    row = run_query(SHOT_SELECT + " WHERE s.shot_id = %s", (shot_id,), fetch_one=True)
    if not row:
        return failure("Shot not found", 404)

    return success({"shot": shot_to_json(row)})


@bidding_bp.route("/shot/<shot_id>", methods=["PUT"])
@token_required
def update_shot_bids(current_user_id, shot_id):
    """Update supervisor_bid, client_bid, or artist_bid for a shot.
    
    Request JSON body (all fields optional):
    {
        "supervisorBid": 5.5,
        "clientBid": 6.0,
        "artistBid": 4.5
    }
    """
    existing = run_query(
        "SELECT department FROM shots WHERE shot_id = %s", (shot_id,), fetch_one=True
    )
    if not existing:
        return failure("Shot not found", 404)

    user = get_user(current_user_id)
    if not _can_access(user, existing["department"]):
        return failure("You are not allowed to modify this shot.", 403)

    data = request.get_json(silent=True) or {}
    field_map = {
        "supervisorBid": "supervisor_bid",
        "clientBid": "client_bid",
        "artistBid": "artist_bid",
    }

    sets = []
    params = []
    for json_key, column in field_map.items():
        if json_key in data:
            value = _to_float(data[json_key], default=0.0)
            sets.append(f"{column} = %s")
            params.append(value)

    if not sets:
        return failure("No bid fields to update.", 400)

    params.append(shot_id)
    run_query(f"UPDATE shots SET {', '.join(sets)} WHERE shot_id = %s", tuple(params))
    write_activity_log(
        current_user_id,
        "Bidding",
        "UPDATE",
        "Shot Bids",
        shot_id,
        {json_key: data.get(json_key) for json_key in field_map if json_key in data},
    )

    row = run_query(SHOT_SELECT + " WHERE s.shot_id = %s", (shot_id,), fetch_one=True)
    return success({"shot": shot_to_json(row)})


@bidding_bp.route("/shot/<shot_id>/approve", methods=["PATCH"])
@token_required
def approve_bid(current_user_id, shot_id):
    """Approve a bid (mark as completed/approved).
    
    Sets shot status to 'Approved' after all bids are finalized.
    """
    existing = run_query(
        "SELECT department, status FROM shots WHERE shot_id = %s", (shot_id,), fetch_one=True
    )
    if not existing:
        return failure("Shot not found", 404)

    user = get_user(current_user_id)
    if not _can_access(user, existing["department"]):
        return failure("You are not allowed to approve this bid.", 403)

    run_query(
        "UPDATE shots SET status = %s WHERE shot_id = %s",
        ("Approved", shot_id),
    )
    write_activity_log(
        current_user_id,
        "Bidding",
        "APPROVE",
        "Shot",
        shot_id,
        {"oldStatus": existing.get("status"), "newStatus": "Approved"},
    )

    row = run_query(SHOT_SELECT + " WHERE s.shot_id = %s", (shot_id,), fetch_one=True)
    return success({"shot": shot_to_json(row)})


@bidding_bp.route("/shot/<shot_id>/reject", methods=["PATCH"])
@token_required
def reject_bid(current_user_id, shot_id):
    """Reject a bid and revert to 'Hold' status for re-bidding."""
    existing = run_query(
        "SELECT department FROM shots WHERE shot_id = %s", (shot_id,), fetch_one=True
    )
    if not existing:
        return failure("Shot not found", 404)

    user = get_user(current_user_id)
    if not _can_access(user, existing["department"]):
        return failure("You are not allowed to reject this bid.", 403)

    run_query(
        "UPDATE shots SET status = %s WHERE shot_id = %s",
        ("Hold", shot_id),
    )
    write_activity_log(
        current_user_id,
        "Bidding",
        "REJECT",
        "Shot",
        shot_id,
        {"oldStatus": existing.get("status"), "newStatus": "Hold"},
    )

    row = run_query(SHOT_SELECT + " WHERE s.shot_id = %s", (shot_id,), fetch_one=True)
    return success({"shot": shot_to_json(row)})
