"""Access Provider: menu permissions per role and per department, plus the
per-department delete / import switches.

Storage (see database/migrations/m015_identity_tables.py):
    menus                        every sidebar menu (route, label, order)
    role_menu_permissions        (role_id, menu_id)        allowed menus per role
    department_menu_permissions  (department_id, menu_id)  allowed menus per department
    departments.delete_enabled / import_enabled            per-department switches
                                                           (NULL = follow global)
    app_settings                 global delete / import switches

A user's effective menus = their role's menus INTERSECT their department's
menus. A role or department with no rows yet gets defaults (so a brand-new
role / department never locks its users out). Admin always gets every menu.
The frontend AccessProvider applies the same rules for the sidebar and route
guard; ``menu_granted_for_user`` applies them on the server.
"""

from flask import Blueprint, request

from auth.middleware import token_required
from common.audit import ensure_activity_table, fetch_activity_logs
from common.db_utils import get_user, run_query
from common.http import failure, success
from database.connection import get_db_cursor
from users import repository as users_repo

access_bp = Blueprint("access", __name__)

USER_MANAGEMENT_ROUTE = "/user-management"

# Old routes for the "Add Users" menu, accepted from older clients.
_ROUTE_ALIASES = {
    "/register": USER_MANAGEMENT_ROUTE,
    "/user-register": USER_MANAGEMENT_ROUTE,
}

_ARTIST_DEFAULTS = {"/home", "/dashboard", "/tasks", "/notifications", "/profile"}

_FULL_ACCESS_DEFAULTS = {
    "/home",
    "/dashboard",
    "/bidding",
    "/projects",
    "/production-management",
    "/assets",
    "/tasks",
    "/review",
    "/feedback",
    "/reports",
    "/teams",
    "/notifications",
    USER_MANAGEMENT_ROUTE,
    "/hrms",
    "/inventory",
    "/profile",
}

_FULL_ACCESS_ROLES = {"Supervisor", "Team Lead", "Admin", "Production", "Management"}


def _canonical_route(route):
    route = (route or "").strip()
    return _ROUTE_ALIASES.get(route, route)


def _is_admin(user):
    role = (user or {}).get("role")
    return isinstance(role, str) and role.strip().lower() == "admin"


# ─── Menus ────────────────────────────────────────────────────────────────────

def _menus():
    return run_query(
        "SELECT menu_id, route, label, sort_order FROM menus "
        "WHERE is_active = 1 ORDER BY sort_order, route",
        fetch_all=True,
    ) or []


def _menu_routes():
    return [m["route"] for m in _menus()]


def _menu_id_map():
    return {m["route"]: m["menu_id"] for m in _menus()}


# ─── Defaults & invariants ────────────────────────────────────────────────────

def _default_routes_for_role(role, all_routes):
    if role == "Admin":
        return sorted(all_routes)
    if role == "Artist":
        return sorted(_ARTIST_DEFAULTS & set(all_routes))
    if role in _FULL_ACCESS_ROLES:
        return sorted(_FULL_ACCESS_DEFAULTS & set(all_routes))
    # New / custom roles get every menu until an Admin narrows them down.
    return sorted(all_routes)


def _default_permissions(roles=None):
    all_routes = _menu_routes()
    roles = roles or users_repo.list_role_names()
    return {role: _default_routes_for_role(role, all_routes) for role in roles}


def _apply_route_invariants(mapping):
    all_routes = _menu_routes()
    for role, routes in list(mapping.items()):
        route_set = set(routes or [])
        route_set.add("/profile")  # personal menu, never revocable
        if role in _FULL_ACCESS_ROLES and "/hrms" in all_routes:
            route_set.add("/hrms")
        if role == "Admin":
            route_set.update(all_routes)
        mapping[role] = sorted(route_set)
    return mapping


def _department_menu_defaults():
    all_routes = _menu_routes()
    return {dept: list(all_routes) for dept in users_repo.list_department_names()}


def _apply_department_route_invariants(mapping):
    for dept, routes in list(mapping.items()):
        mapping[dept] = sorted(set(routes or []) | {"/home", "/profile"})
    return mapping


# ─── Role permissions ─────────────────────────────────────────────────────────

def _fetch_permissions():
    """{role_name: [allowed routes]} for every role."""
    rows = run_query(
        """
        SELECT r.role_name, m.route
        FROM role_menu_permissions p
        JOIN roles r ON r.role_id = p.role_id
        JOIN menus m ON m.menu_id = p.menu_id
        WHERE p.is_allowed = 1 AND m.is_active = 1
        """,
        fetch_all=True,
    ) or []
    roles = users_repo.list_role_names()
    mapping = {role: [] for role in roles}
    for row in rows:
        mapping.setdefault(row["role_name"], []).append(row["route"])
    # Roles without any rows (never configured) get their defaults.
    defaults = _default_permissions(roles=list(mapping))
    for role, routes in mapping.items():
        if not routes:
            mapping[role] = defaults[role]
    return _apply_route_invariants(mapping)


def _validate_permissions(payload):
    if not isinstance(payload, dict):
        return None, "permissions must be an object"
    known_roles = {name.lower(): name for name in users_repo.list_role_names()}
    valid_routes = set(_menu_routes())
    normalized = {}
    for role, routes in payload.items():
        if not isinstance(role, str) or not role.strip():
            return None, "Role names must be non-empty strings"
        canonical_role = known_roles.get(role.strip().lower())
        if not canonical_role:
            return None, f"Unknown role '{role}'"
        if not isinstance(routes, list):
            return None, f"Routes for role '{role}' must be a list"
        role_routes = set()
        for route in routes:
            canonical = _canonical_route(route)
            if canonical not in valid_routes:
                return None, f"Invalid route '{route}' for role '{role}'"
            role_routes.add(canonical)
        normalized[canonical_role] = sorted(role_routes)
    # Roles the client didn't send (e.g. created after the screen loaded) keep
    # their current permissions rather than being wiped.
    current = _fetch_permissions()
    for role in known_roles.values():
        normalized.setdefault(role, current.get(role, []))
    return _apply_route_invariants(normalized), None


def _replace_permission_rows(table, owner_col, rows):
    """Replace every row of a permission table with ``rows`` of
    (owner_id, menu_id)."""
    with get_db_cursor(commit=True) as cursor:
        cursor.execute(f"DELETE FROM {table}")
        if rows:
            cursor.executemany(
                f"INSERT INTO {table} ({owner_col}, menu_id, is_allowed) "
                "VALUES (%s, %s, 1)",
                rows,
            )


def _save_permissions(mapping):
    role_ids = {r["role_name"]: r["role_id"] for r in users_repo.list_roles()}
    menu_ids = _menu_id_map()
    rows = [
        (role_ids[role], menu_ids[route])
        for role, routes in mapping.items()
        if role in role_ids
        for route in routes
        if route in menu_ids
    ]
    _replace_permission_rows("role_menu_permissions", "role_id", rows)


def _diff_permissions(previous, current, key="role"):
    changes = []
    for owner in sorted(set(previous) | set(current)):
        prev_routes = set(previous.get(owner, []))
        curr_routes = set(current.get(owner, []))
        for route in _menu_routes():
            old_allowed = route in prev_routes
            new_allowed = route in curr_routes
            if old_allowed != new_allowed:
                changes.append(
                    {
                        key: owner,
                        "route": route,
                        "oldAllowed": old_allowed,
                        "newAllowed": new_allowed,
                    }
                )
    return changes


# ─── Department permissions ───────────────────────────────────────────────────

def _fetch_department_menu_permissions():
    """{department_name: [allowed routes]}; unconfigured departments get
    every menu."""
    rows = run_query(
        """
        SELECT d.department_name, m.route
        FROM department_menu_permissions p
        JOIN departments d ON d.department_id = p.department_id
        JOIN menus m ON m.menu_id = p.menu_id
        WHERE p.is_allowed = 1 AND m.is_active = 1
        """,
        fetch_all=True,
    ) or []
    mapping = {dept: [] for dept in users_repo.list_department_names()}
    for row in rows:
        mapping.setdefault(row["department_name"], []).append(row["route"])
    all_routes = _menu_routes()
    for dept, routes in mapping.items():
        if not routes:
            mapping[dept] = list(all_routes)
    return _apply_department_route_invariants(mapping)


def _validate_department_menu_permissions(payload):
    if not isinstance(payload, dict):
        return None, "departmentMenus must be an object"
    known = {name.lower(): name for name in users_repo.list_department_names()}
    valid_routes = set(_menu_routes())
    normalized = {}
    for dept, routes in payload.items():
        if not isinstance(dept, str) or not dept.strip():
            return None, "Department names must be non-empty strings"
        canonical_dept = known.get(dept.strip().lower())
        if not canonical_dept:
            return None, f"Unknown department '{dept}'"
        if not isinstance(routes, list):
            return None, f"Routes for department '{dept}' must be a list"
        dept_routes = set()
        for route in routes:
            canonical = _canonical_route(route)
            if canonical not in valid_routes:
                return None, f"Invalid route '{route}' for department '{dept}'"
            dept_routes.add(canonical)
        normalized[canonical_dept] = sorted(dept_routes)
    current = _fetch_department_menu_permissions()
    for dept in known.values():
        normalized.setdefault(dept, current.get(dept, []))
    return _apply_department_route_invariants(normalized), None


def _save_department_menu_permissions(mapping):
    dept_ids = {
        d["department_name"]: d["department_id"] for d in users_repo.list_departments()
    }
    menu_ids = _menu_id_map()
    rows = [
        (dept_ids[dept], menu_ids[route])
        for dept, routes in mapping.items()
        if dept in dept_ids
        for route in routes
        if route in menu_ids
    ]
    _replace_permission_rows("department_menu_permissions", "department_id", rows)


# ─── Effective access for one user (server-side enforcement) ──────────────────

def allowed_routes_for_user(user):
    """Set of routes the access matrix grants this user."""
    if not user:
        return set()
    all_routes = _menu_routes()
    if _is_admin(user):
        return set(all_routes)
    role = (user.get("role") or "").strip()
    try:
        role_rows = run_query(
            "SELECT m.route FROM role_menu_permissions p "
            "JOIN menus m ON m.menu_id = p.menu_id "
            "WHERE p.role_id = %s AND p.is_allowed = 1 AND m.is_active = 1",
            (user.get("role_id"),),
            fetch_all=True,
        ) or []
        routes = {r["route"] for r in role_rows}
        if not routes:
            routes = set(_default_routes_for_role(role, all_routes))
        routes = set(_apply_route_invariants({role: routes})[role])

        if user.get("department_id") is not None:
            dept_rows = run_query(
                "SELECT m.route FROM department_menu_permissions p "
                "JOIN menus m ON m.menu_id = p.menu_id "
                "WHERE p.department_id = %s AND p.is_allowed = 1 AND m.is_active = 1",
                (user.get("department_id"),),
                fetch_all=True,
            ) or []
            dept_routes = {r["route"] for r in dept_rows}
            if dept_routes:
                routes &= dept_routes | {"/home", "/profile"}
        return routes
    except Exception:
        # Permission tables unavailable -> grant nothing; callers fall back to
        # their own role checks.
        return set()


def menu_granted_for_user(user, route):
    """True when the Access Provider matrix grants ``route`` to the user."""
    return _canonical_route(route) in allowed_routes_for_user(user)


# ─── Per-department delete / import switches ──────────────────────────────────

_GLOBAL_SWITCH_KEYS = {
    "delete_enabled": "delete_options_enabled",
    "import_enabled": "import_options_enabled",
}


def _ensure_settings_table():
    run_query(
        """
        CREATE TABLE IF NOT EXISTS app_settings (
            setting_key VARCHAR(64) PRIMARY KEY,
            setting_value VARCHAR(255) NOT NULL,
            updated_by_user_id VARCHAR(20),
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                ON UPDATE CURRENT_TIMESTAMP
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )


def _global_switch(column):
    """Global switch value; anything but "0" (including unset) is enabled."""
    try:
        _ensure_settings_table()
        row = run_query(
            "SELECT setting_value FROM app_settings WHERE setting_key = %s",
            (_GLOBAL_SWITCH_KEYS[column],),
            fetch_one=True,
        )
        return not (row and row.get("setting_value") == "0")
    except Exception:
        return True


def _switch_for_department(column, department=None):
    """A department's own switch when set, otherwise the global one."""
    if department and department.strip():
        row = run_query(
            f"SELECT {column} AS v FROM departments WHERE department_name = %s",
            (department.strip(),),
            fetch_one=True,
        )
        if row and row["v"] is not None:
            return bool(row["v"])
    return _global_switch(column)


def _switch_map(column):
    """{department_name: bool} for every department."""
    fallback = _global_switch(column)
    return {
        d["department_name"]: (fallback if d[column] is None else bool(d[column]))
        for d in users_repo.list_departments()
    }


def _set_switch(column, user_id, enabled, department=None):
    """Returns an error message, or None on success."""
    if department and department.strip():
        if not users_repo.find_department(department):
            return f"Unknown department '{department}'"
        run_query(
            f"UPDATE departments SET {column} = %s WHERE department_name = %s",
            (1 if enabled else 0, department.strip()),
        )
        return None
    _ensure_settings_table()
    run_query(
        """
        INSERT INTO app_settings (setting_key, setting_value, updated_by_user_id)
        VALUES (%s, %s, %s)
        ON DUPLICATE KEY UPDATE
            setting_value = VALUES(setting_value),
            updated_by_user_id = VALUES(updated_by_user_id)
        """,
        (_GLOBAL_SWITCH_KEYS[column], "1" if enabled else "0", user_id),
    )
    return None


def delete_enabled_for_user(user):
    """True when the user's department has delete enabled (enforced by every
    DELETE endpoint)."""
    if not user:
        return False
    return _switch_for_department("delete_enabled", user.get("department"))


def import_enabled_for_user(user):
    """True when the user's department has import / create enabled."""
    if not user:
        return False
    return _switch_for_department("import_enabled", user.get("department"))


# ─── Audit ────────────────────────────────────────────────────────────────────
# Audit rows keep role / department / route as text on purpose: history must
# stay readable after a role, department or menu is renamed or removed.

def _ensure_audit_tables():
    ensure_activity_table()
    run_query(
        """
        CREATE TABLE IF NOT EXISTS role_menu_permission_audit (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            changed_by_user_id VARCHAR(20) NOT NULL,
            action VARCHAR(30) NOT NULL,
            role VARCHAR(50) NOT NULL,
            route VARCHAR(100) NOT NULL,
            old_allowed TINYINT(1) NOT NULL,
            new_allowed TINYINT(1) NOT NULL,
            changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_audit_changed_at (changed_at DESC),
            INDEX idx_audit_actor (changed_by_user_id),
            INDEX idx_audit_role_route (role, route)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )
    run_query(
        """
        CREATE TABLE IF NOT EXISTS department_menu_permission_audit (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            changed_by_user_id VARCHAR(20) NOT NULL,
            action VARCHAR(30) NOT NULL,
            department VARCHAR(50) NOT NULL,
            route VARCHAR(100) NOT NULL,
            old_allowed TINYINT(1) NOT NULL,
            new_allowed TINYINT(1) NOT NULL,
            changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_audit_changed_at (changed_at DESC),
            INDEX idx_audit_actor (changed_by_user_id),
            INDEX idx_audit_dept_route (department, route)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )


def _write_audit(table, owner_col, changed_by_user_id, action, changes, key):
    for change in changes:
        run_query(
            f"""
            INSERT INTO {table}
                (changed_by_user_id, action, {owner_col}, route, old_allowed, new_allowed)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                changed_by_user_id,
                action,
                change[key],
                change["route"],
                1 if change["oldAllowed"] else 0,
                1 if change["newAllowed"] else 0,
            ),
        )


def _fetch_permission_audit(table, owner_col, entity_type, limit):
    rows = run_query(
        f"""
        SELECT a.id, a.changed_by_user_id, u.name AS changed_by_name,
               u.email AS changed_by_username, a.action, a.{owner_col} AS owner,
               a.route, a.old_allowed, a.new_allowed, a.changed_at
        FROM {table} a
        LEFT JOIN users u ON u.user_id = a.changed_by_user_id
        ORDER BY a.changed_at DESC, a.id DESC
        LIMIT %s
        """,
        (limit,),
        fetch_all=True,
    ) or []
    return [
        {
            "id": int(r["id"]),
            "changedByUserId": r["changed_by_user_id"],
            "changedByName": r.get("changed_by_name"),
            "changedByUsername": r.get("changed_by_username"),
            "action": r["action"],
            "role": r["owner"],
            "route": r["route"],
            "oldAllowed": bool(r["old_allowed"]),
            "newAllowed": bool(r["new_allowed"]),
            "changedAt": r["changed_at"].isoformat() if r.get("changed_at") else None,
            "module": "Access Provider",
            "entityType": entity_type,
            "entityId": r["route"],
            "details": {
                owner_col: r["owner"],
                "oldAllowed": bool(r["old_allowed"]),
                "newAllowed": bool(r["new_allowed"]),
            },
        }
        for r in rows
    ]


def _fetch_all_audit_logs(limit=500):
    logs = _fetch_permission_audit(
        "role_menu_permission_audit", "role", "Menu Permission", limit
    )
    logs.extend(
        _fetch_permission_audit(
            "department_menu_permission_audit",
            "department",
            "Department Menu Permission",
            limit,
        )
    )
    logs.extend(fetch_activity_logs(limit=limit))
    logs.sort(key=lambda row: row.get("changedAt") or "", reverse=True)
    return logs[:limit]


# ─── Response payload ─────────────────────────────────────────────────────────

def _access_payload(permissions=None, department_menus=None):
    permissions = permissions or _fetch_permissions()
    return {
        "permissions": permissions,
        "roles": users_repo.list_role_names(),
        "routes": _menu_routes(),
        "menus": [
            {"route": m["route"], "label": m["label"], "sortOrder": m["sort_order"]}
            for m in _menus()
        ],
        "departmentMenus": department_menus or _fetch_department_menu_permissions(),
        **_settings_payload(),
    }


# ─── Endpoints ────────────────────────────────────────────────────────────────

@access_bp.route("/permissions", methods=["GET"])
@token_required
def get_permissions(current_user_id):
    _ensure_audit_tables()
    payload = _access_payload()
    if _is_admin(get_user(current_user_id)):
        payload["logs"] = _fetch_all_audit_logs()
    return success(payload)


@access_bp.route("/my-menus", methods=["GET"])
@token_required
def my_menus(current_user_id):
    """Routes the signed-in user may open (same rules the server enforces)."""
    user = get_user(current_user_id)
    allowed = allowed_routes_for_user(user)
    return success({"routes": [r for r in _menu_routes() if r in allowed]})


@access_bp.route("/permissions", methods=["PUT"])
@token_required
def update_permissions(current_user_id):
    if not _is_admin(get_user(current_user_id)):
        return failure("Only Admin can update access permissions.", 403)
    _ensure_audit_tables()

    data = request.get_json(silent=True) or {}
    normalized, error = _validate_permissions(data.get("permissions"))
    if error:
        return failure(error, 400)

    dept_normalized = None
    if data.get("departmentMenus") is not None:
        dept_normalized, dept_error = _validate_department_menu_permissions(
            data.get("departmentMenus")
        )
        if dept_error:
            return failure(dept_error, 400)

    previous = _fetch_permissions()
    changes = _diff_permissions(previous, normalized, key="role")
    _save_permissions(normalized)
    _write_audit(
        "role_menu_permission_audit", "role", current_user_id, "update", changes, "role"
    )

    if dept_normalized is not None:
        previous_dept = _fetch_department_menu_permissions()
        dept_changes = _diff_permissions(previous_dept, dept_normalized, key="department")
        _save_department_menu_permissions(dept_normalized)
        _write_audit(
            "department_menu_permission_audit",
            "department",
            current_user_id,
            "update",
            dept_changes,
            "department",
        )

    payload = _access_payload()
    payload.update(
        {"changes": changes, "changedCount": len(changes), "logs": _fetch_all_audit_logs()}
    )
    return success(payload)


def _settings_payload():
    return {
        "deleteEnabled": _global_switch("delete_enabled"),
        "departments": _switch_map("delete_enabled"),
        "importEnabled": _global_switch("import_enabled"),
        "importDepartments": _switch_map("import_enabled"),
    }


@access_bp.route("/settings", methods=["GET"])
@token_required
def get_access_settings(current_user_id):
    """Global + per-department delete and import switches."""
    return success(_settings_payload())


@access_bp.route("/settings", methods=["PUT"])
@token_required
def update_access_settings(current_user_id):
    if not _is_admin(get_user(current_user_id)):
        return failure("Only Admin can update access settings.", 403)

    data = request.get_json(silent=True) or {}
    # Each switch family is optional, so the Delete and Import dialogs never
    # clobber each other.
    raw_delete = data.get("deleteEnabled")
    raw_import = data.get("importEnabled")
    if raw_delete is None and raw_import is None:
        return failure("Provide 'deleteEnabled' and/or 'importEnabled' as a boolean.", 400)
    if raw_delete is not None and not isinstance(raw_delete, bool):
        return failure("'deleteEnabled' must be a boolean.", 400)
    if raw_import is not None and not isinstance(raw_import, bool):
        return failure("'importEnabled' must be a boolean.", 400)

    department = (data.get("department") or "").strip() or None
    for column, value in (("delete_enabled", raw_delete), ("import_enabled", raw_import)):
        if value is None:
            continue
        error = _set_switch(column, current_user_id, value, department=department)
        if error:
            return failure(error, 400)
    return success(_settings_payload())


@access_bp.route("/permissions/reset", methods=["POST"])
@token_required
def reset_permissions(current_user_id):
    if not _is_admin(get_user(current_user_id)):
        return failure("Only Admin can reset access permissions.", 403)
    _ensure_audit_tables()

    previous = _fetch_permissions()
    defaults = _apply_route_invariants(_default_permissions())
    changes = _diff_permissions(previous, defaults, key="role")
    _save_permissions(defaults)
    _write_audit(
        "role_menu_permission_audit", "role", current_user_id, "reset", changes, "role"
    )

    previous_dept = _fetch_department_menu_permissions()
    dept_defaults = _apply_department_route_invariants(_department_menu_defaults())
    dept_changes = _diff_permissions(previous_dept, dept_defaults, key="department")
    _save_department_menu_permissions(dept_defaults)
    _write_audit(
        "department_menu_permission_audit",
        "department",
        current_user_id,
        "reset",
        dept_changes,
        "department",
    )

    payload = _access_payload()
    payload.update(
        {"changes": changes, "changedCount": len(changes), "logs": _fetch_all_audit_logs()}
    )
    return success(payload)


@access_bp.route("/permissions/audit", methods=["GET"])
@token_required
def permission_audit(current_user_id):
    if not _is_admin(get_user(current_user_id)):
        return failure("Only Admin can view access audit logs.", 403)
    _ensure_audit_tables()
    try:
        limit = int(request.args.get("limit", 200))
    except (TypeError, ValueError):
        limit = 200
    return success({"logs": _fetch_all_audit_logs(max(1, min(limit, 1000)))})
