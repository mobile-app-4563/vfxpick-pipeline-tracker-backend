"""Teams routes.

Lists all artists grouped under their respective department (ROTO, PAINT, MM,
COMP) along with their experience level, to give visibility of team structure.
"""

from flask import Blueprint, request

from auth.middleware import token_required
from access.routes import delete_enabled_for_user, menu_granted_for_user
from common.constants import ARTIST_LEVELS, BROAD_ACCESS_ROLES
from common.audit import write_activity_log
from common.db_utils import get_user, initials, invalidate_user_cache, run_query
from common.http import failure, success
from users import repository as users_repo

teams_bp = Blueprint("teams", __name__)


def _known_departments():
    """Departments in display order, from the departments table."""
    return users_repo.list_department_names()


def _serialize(row):
    return {
        "userId": row["user_id"],
        "name": row["name"],
        "department": row["department"],
        "role": row["role"],
        "level": row["level"],
        "avatar": row["avatar"],
    }


@teams_bp.route("", methods=["GET"])
@teams_bp.route("/", methods=["GET"])
@token_required
def teams(current_user_id):
    """Return artists grouped by department. 
    
    Optional ?department= filter.
    
    Access Control:
    - Admin/Production/Management: see all departments
    - Supervisor/Team Lead/Artist: see only their own department
    """
    user = get_user(current_user_id)
    requested_department = (request.args.get("department") or "").strip() or None
    restricted_department = None
    if (
        user
        and user["role"] not in BROAD_ACCESS_ROLES
        and not menu_granted_for_user(user, "/teams")
    ):
        restricted_department = user.get("department")
        if requested_department and requested_department != restricted_department:
            return failure("You are not allowed to view this department.", 403)
    
    # Build the WHERE clause
    query = """
        SELECT user_id, name, department, role, level, avatar
        FROM user_details
        WHERE status = 'Active'
    """
    params = []

    effective_department = restricted_department or requested_department
    if effective_department:
        query += " AND department = %s"
        params.append(effective_department)

    query += " ORDER BY department, FIELD(level, 'Senior', 'Mid', 'Junior'), name"

    rows = run_query(query, tuple(params), fetch_all=True) or []

    if effective_department:
        department_order = [effective_department]
    elif restricted_department:
        department_order = [restricted_department]
    else:
        department_order = _known_departments()

    departments = []
    for dept in department_order:
        members = [_serialize(r) for r in rows if r["department"] == dept]
        departments.append({"department": dept, "members": members})

    return success({"departments": departments})


@teams_bp.route("", methods=["POST"])
@teams_bp.route("/", methods=["POST"])
@token_required
def add_member(current_user_id):
    """Create a new team member (artist). Restricted to broad-access roles."""
    user = get_user(current_user_id)
    if not user or user["role"] not in BROAD_ACCESS_ROLES:
        return failure("You are not allowed to add team members.", 403)

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    department = (data.get("department") or "").strip()
    role = (data.get("role") or "Artist").strip() or "Artist"
    level = (data.get("level") or "").strip() or None
    password = data.get("password") or "password123"

    if not all([name, email, department]):
        return failure("name, email and department are required.", 400)
    if level and level not in ARTIST_LEVELS:
        return failure("Invalid level.", 400)
    role_row = users_repo.find_role(role)
    if not role_row:
        return failure("Invalid role.", 400)
    if role_row["role_name"] == "Admin" and user["role"] != "Admin":
        return failure("Only an Admin can create Admin users.", 403)
    dept_row = users_repo.find_department(department)
    if not dept_row:
        return failure("Invalid department.", 400)
    if users_repo.email_in_use(email):
        return failure("Email is already registered.", 409)

    user_id = users_repo.create_user(
        name=name,
        email=email,
        password=password,
        role_id=role_row["role_id"],
        department_id=dept_row["department_id"],
        level=level,
    )
    avatar = initials(name)
    role = role_row["role_name"]
    department = dept_row["department_name"]
    write_activity_log(
        current_user_id,
        "Teams",
        "CREATE",
        "Team Member",
        user_id,
        {"name": name, "email": email, "department": department, "role": role},
    )

    return success(
        {
            "member": {
                "userId": user_id,
                "name": name,
                "department": department,
                "role": role,
                "level": level,
                "avatar": avatar,
            }
        },
        201,
    )


@teams_bp.route("/<user_id>", methods=["DELETE"])
@token_required
def remove_member(current_user_id, user_id):
    """Remove a team member. Gated by the per-department delete switch
    (Access Provider page); broad-access roles are no longer required."""
    actor = get_user(current_user_id)
    if not delete_enabled_for_user(actor):
        return failure(
            "Access denied: delete is disabled for your department", 403
        )
    if user_id == current_user_id:
        return failure("You cannot remove your own account.", 400)

    member = get_user(user_id)
    if not member:
        return failure("Team member not found", 404)

    # Unassign and reset any shots currently allocated to this member.
    # (the artist_id FK is ON DELETE SET NULL, but we reset the status too.)
    run_query(
        "UPDATE shots SET artist_status = 'YTS', artist_bid = 0, allocated_date = NULL WHERE artist_id = %s",
        (user_id,),
    )
    run_query("DELETE FROM users WHERE user_id = %s", (user_id,))
    invalidate_user_cache(user_id)
    write_activity_log(
        current_user_id,
        "Teams",
        "DELETE",
        "Team Member",
        user_id,
        {"name": member.get("name"), "role": member.get("role")},
    )

    return success({"message": "Team member removed", "userId": user_id})


@teams_bp.route("/<user_id>", methods=["PUT"])
@token_required
def update_member(current_user_id, user_id):
    """Update a team member. Restricted to broad-access roles."""
    actor = get_user(current_user_id)
    if not actor or actor["role"] not in BROAD_ACCESS_ROLES:
        return failure("You are not allowed to update team members.", 403)

    member = get_user(user_id)
    if not member:
        return failure("Team member not found", 404)

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    department = (data.get("department") or "").strip()
    role = (data.get("role") or "").strip()
    level = (data.get("level") or "").strip() or None

    if not name or not department or not role:
        return failure("name, department and role are required.", 400)
    # Validated against the master tables, so departments / roles added at
    # runtime are accepted (the old check used a hard-coded list).
    dept_row = users_repo.find_department(department)
    if not dept_row:
        return failure("Invalid department.", 400)
    role_row = users_repo.find_role(role)
    if not role_row:
        return failure("Invalid role.", 400)
    role = role_row["role_name"]
    if (role == "Admin" or member.get("role") == "Admin") and actor["role"] != "Admin":
        return failure("Only an Admin can edit Admin users or grant the Admin role.", 403)
    if level and level not in ARTIST_LEVELS:
        return failure("Invalid level.", 400)
    if role != "Artist":
        level = None

    avatar = initials(name)
    run_query(
        """
        UPDATE users
        SET name = %s, department_id = %s, role_id = %s, level = %s, avatar = %s
        WHERE user_id = %s
        """,
        (name, dept_row["department_id"], role_row["role_id"], level, avatar, user_id),
    )
    invalidate_user_cache(user_id)
    department = dept_row["department_name"]

    write_activity_log(
        current_user_id,
        "Teams",
        "UPDATE",
        "Team Member",
        user_id,
        {
            "oldRole": member.get("role"),
            "newRole": role,
            "oldDepartment": member.get("department"),
            "newDepartment": department,
        },
    )

    updated = get_user(user_id)
    return success({"member": _serialize(updated)})
