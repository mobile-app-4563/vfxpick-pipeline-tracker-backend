"""User Management API (/api/users).

Every endpoint requires the User Management menu (``/user-management``),
granted per role / department on the Access Provider screen; Admin always has
it. Roles and departments are created through /api/auth/roles and
/api/auth/departments, which use the same permission.

Guards:
  * only an Admin may create an Admin, or edit / disable an existing Admin;
  * nobody can change their own role, department or status here, so a user
    cannot lock themselves out or grant themselves more access.
"""

import re

from flask import Blueprint, request

from access.routes import USER_MANAGEMENT_ROUTE, menu_granted_for_user
from auth.middleware import token_required
from common.audit import write_activity_log
from common.constants import ARTIST_LEVELS
from common.db_utils import get_user, initials, invalidate_user_cache, run_query
from common.http import failure, success
from common.options_store import ARTIST_LEVEL_CATEGORY, list_options
from users import repository as repo

users_bp = Blueprint("users", __name__)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MIN_PASSWORD = 6


def _is_admin(user):
    return (user or {}).get("role", "").strip().lower() == "admin"


def _actor_or_error(current_user_id):
    actor = get_user(current_user_id)
    if not actor or not menu_granted_for_user(actor, USER_MANAGEMENT_ROUTE):
        return None, failure("You do not have access to User Management.", 403)
    return actor, None


def _artist_levels():
    levels = list(ARTIST_LEVELS)
    for value in list_options(ARTIST_LEVEL_CATEGORY):
        if value not in levels:
            levels.append(value)
    return levels


def _clean(value, max_len):
    text = (value or "").strip() if isinstance(value, str) else ""
    return text[:max_len] if text else None


def _validate(data, *, creating, existing=None):
    """Validate a create / update payload. Returns (fields, error_message)."""
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not name:
        return None, "Name is required."
    if len(name) > 100:
        return None, "Name must be 100 characters or fewer."
    if not email or not _EMAIL_RE.match(email) or len(email) > 150:
        return None, "A valid email is required."
    if repo.email_in_use(email, exclude_user_id=existing and existing["user_id"]):
        return None, "Email is already registered to another user."
    if creating and len(password) < _MIN_PASSWORD:
        return None, f"Password must be at least {_MIN_PASSWORD} characters."
    if not creating and password and len(password) < _MIN_PASSWORD:
        return None, f"Password must be at least {_MIN_PASSWORD} characters."

    role = repo.find_role(role_id=data.get("roleId")) if data.get("roleId") else repo.find_role(
        data.get("role")
    )
    if not role:
        return None, "Select a valid role."
    department = (
        repo.find_department(department_id=data.get("departmentId"))
        if data.get("departmentId")
        else repo.find_department(data.get("department"))
    )
    if not department:
        return None, "Select a valid department."

    status = data.get("status") or (existing["status"] if existing else "Active")
    if status not in repo.USER_STATUSES:
        return None, "Status must be Active or Disabled."

    level = _clean(data.get("level"), 20)
    if role["role_name"] != "Artist":
        level = None  # level only applies to artists (same rule as Teams)
    elif level and level not in _artist_levels():
        return None, f"Level must be one of: {', '.join(_artist_levels())}."

    return {
        "name": name,
        "email": email,
        "password": password,
        "role": role,
        "department": department,
        "status": status,
        "level": level,
        "phone": _clean(data.get("phone"), 20),
        "employee_id": _clean(data.get("employeeId"), 50),
    }, None


# ─── Read ─────────────────────────────────────────────────────────────────────

@users_bp.route("", methods=["GET"])
@users_bp.route("/", methods=["GET"])
@token_required
def list_users(current_user_id):
    """All users, optionally filtered by ?q= (name / email / employee id),
    ?roleId=, ?departmentId=, ?status=."""
    _, error = _actor_or_error(current_user_id)
    if error:
        return error

    clauses, params = [], []
    q = (request.args.get("q") or "").strip().lower()
    if q:
        clauses.append(
            "(LOWER(name) LIKE %s OR LOWER(email) LIKE %s "
            "OR LOWER(COALESCE(employee_id_ext, '')) LIKE %s)"
        )
        like = f"%{q}%"
        params += [like, like, like]
    for arg, column in (("roleId", "role_id"), ("departmentId", "department_id")):
        value = request.args.get(arg, type=int)
        if value:
            clauses.append(f"{column} = %s")
            params.append(value)
    status = request.args.get("status")
    if status in repo.USER_STATUSES:
        clauses.append("status = %s")
        params.append(status)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = run_query(
        f"SELECT {repo.USER_COLUMNS} FROM user_details {where} "
        "ORDER BY status = 'Disabled', name",
        tuple(params),
        fetch_all=True,
    ) or []
    return success({"users": [repo.serialize_user(r) for r in rows], "total": len(rows)})


@users_bp.route("/lookups", methods=["GET"])
@token_required
def lookups(current_user_id):
    """Roles, departments, levels and statuses for the user form."""
    actor, error = _actor_or_error(current_user_id)
    if error:
        return error
    return success(
        {
            "roles": [
                {
                    "roleId": r["role_id"],
                    "name": r["role_name"],
                    "isSystem": bool(r["is_system"]),
                    "userCount": int(r["user_count"]),
                }
                for r in repo.list_roles()
            ],
            "departments": [
                {
                    "departmentId": d["department_id"],
                    "name": d["department_name"],
                    "isPipeline": bool(d["is_pipeline"]),
                    "userCount": int(d["user_count"]),
                }
                for d in repo.list_departments()
            ],
            "levels": _artist_levels(),
            "statuses": list(repo.USER_STATUSES),
            "canAssignAdmin": _is_admin(actor),
        }
    )


# ─── Write ────────────────────────────────────────────────────────────────────

@users_bp.route("", methods=["POST"])
@users_bp.route("/", methods=["POST"])
@token_required
def create_user(current_user_id):
    actor, error = _actor_or_error(current_user_id)
    if error:
        return error

    fields, message = _validate(request.get_json(silent=True) or {}, creating=True)
    if message:
        return failure(message, 400)
    if fields["role"]["role_name"] == "Admin" and not _is_admin(actor):
        return failure("Only an Admin can create Admin users.", 403)

    user_id = repo.create_user(
        name=fields["name"],
        email=fields["email"],
        password=fields["password"],
        role_id=fields["role"]["role_id"],
        department_id=fields["department"]["department_id"],
        level=fields["level"],
        status=fields["status"],
        phone=fields["phone"],
        employee_id=fields["employee_id"],
    )
    write_activity_log(
        current_user_id,
        "User Management",
        "CREATE",
        "User",
        user_id,
        {
            "name": fields["name"],
            "email": fields["email"],
            "role": fields["role"]["role_name"],
            "department": fields["department"]["department_name"],
        },
    )
    return success({"user": repo.serialize_user(repo.fetch_user(user_id))}, 201)


@users_bp.route("/<user_id>", methods=["PUT"])
@token_required
def update_user(current_user_id, user_id):
    actor, error = _actor_or_error(current_user_id)
    if error:
        return error
    existing = repo.fetch_user(user_id)
    if not existing:
        return failure("User not found.", 404)

    fields, message = _validate(
        request.get_json(silent=True) or {}, creating=False, existing=existing
    )
    if message:
        return failure(message, 400)

    touches_admin = existing["role"] == "Admin" or fields["role"]["role_name"] == "Admin"
    if touches_admin and not _is_admin(actor):
        return failure("Only an Admin can edit Admin users or grant the Admin role.", 403)
    if user_id == current_user_id and (
        fields["role"]["role_id"] != existing["role_id"]
        or fields["department"]["department_id"] != existing["department_id"]
        or fields["status"] != existing["status"]
    ):
        return failure(
            "You cannot change your own role, department or status.", 400
        )

    sets = [
        "name = %s", "email = %s", "role_id = %s", "department_id = %s",
        "level = %s", "status = %s", "phone = %s", "employee_id_ext = %s",
        "avatar = %s",
    ]
    params = [
        fields["name"], fields["email"], fields["role"]["role_id"],
        fields["department"]["department_id"], fields["level"], fields["status"],
        fields["phone"], fields["employee_id"], initials(fields["name"]),
    ]
    if fields["password"]:
        sets.append("password_hash = %s")
        params.append(repo.hash_password(fields["password"]))
    params.append(user_id)
    run_query(f"UPDATE users SET {', '.join(sets)} WHERE user_id = %s", tuple(params))
    invalidate_user_cache(user_id)

    write_activity_log(
        current_user_id,
        "User Management",
        "UPDATE",
        "User",
        user_id,
        {
            "oldRole": existing["role"],
            "newRole": fields["role"]["role_name"],
            "oldDepartment": existing["department"],
            "newDepartment": fields["department"]["department_name"],
            "oldStatus": existing["status"],
            "newStatus": fields["status"],
            "passwordReset": bool(fields["password"]),
        },
    )
    return success({"user": repo.serialize_user(repo.fetch_user(user_id))})


@users_bp.route("/<user_id>/status", methods=["PATCH"])
@token_required
def set_status(current_user_id, user_id):
    """Enable / disable an account. Disabled users cannot sign in."""
    actor, error = _actor_or_error(current_user_id)
    if error:
        return error
    status = (request.get_json(silent=True) or {}).get("status")
    if status not in repo.USER_STATUSES:
        return failure("Status must be Active or Disabled.", 400)
    existing = repo.fetch_user(user_id)
    if not existing:
        return failure("User not found.", 404)
    if user_id == current_user_id:
        return failure("You cannot change your own status.", 400)
    if existing["role"] == "Admin" and not _is_admin(actor):
        return failure("Only an Admin can disable an Admin user.", 403)

    run_query("UPDATE users SET status = %s WHERE user_id = %s", (status, user_id))
    invalidate_user_cache(user_id)
    write_activity_log(
        current_user_id,
        "User Management",
        "UPDATE",
        "User Status",
        user_id,
        {"oldStatus": existing["status"], "newStatus": status},
    )
    return success({"user": repo.serialize_user(repo.fetch_user(user_id))})
