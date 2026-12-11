"""Single access point for users, roles and departments.

Tables (see database/migrations/m015_identity_tables.py):
    roles(role_id, role_name, ...)
    departments(department_id, department_name, is_pipeline, ...)
    users(user_id, ..., role_id, department_id)
    VIEW user_details - users joined to their role / department names

Read users through ``user_details`` (it exposes ``role`` and ``department``
as names, so callers keep working with names). Write users with ids resolved
here. Never write role / department text anywhere else.
"""

import bcrypt

from common.db_utils import generate_prefixed_id, initials, run_query

USER_STATUSES = ("Active", "Disabled")

USER_COLUMNS = (
    "user_id, name, email, role_id, role, department_id, department, level, "
    "status, avatar, phone, employee_id_ext, created_at, updated_at"
)


# ─── Roles ────────────────────────────────────────────────────────────────────

def list_roles():
    return run_query(
        """
        SELECT r.role_id, r.role_name, r.description, r.is_system, r.sort_order,
               (SELECT COUNT(*) FROM users u WHERE u.role_id = r.role_id) AS user_count
        FROM roles r
        ORDER BY r.sort_order, r.role_name
        """,
        fetch_all=True,
    ) or []


def list_role_names():
    return [r["role_name"] for r in list_roles()]


def find_role(name=None, role_id=None):
    """Role row by id, or by name (case-insensitive), or None."""
    if role_id is not None:
        return run_query(
            "SELECT role_id, role_name, is_system FROM roles WHERE role_id = %s",
            (role_id,),
            fetch_one=True,
        )
    name = (name or "").strip()
    if not name:
        return None
    return run_query(
        "SELECT role_id, role_name, is_system FROM roles WHERE role_name = %s",
        (name,),
        fetch_one=True,
    )


def ensure_role(name):
    """Create the role if it doesn't exist; return its row."""
    name = (name or "").strip()[:50]
    if not name:
        return None
    run_query("INSERT IGNORE INTO roles (role_name) VALUES (%s)", (name,))
    return find_role(name)


# ─── Departments ──────────────────────────────────────────────────────────────

def list_departments(pipeline_only=False):
    where = "WHERE d.is_pipeline = 1" if pipeline_only else ""
    return run_query(
        f"""
        SELECT d.department_id, d.department_name, d.is_pipeline, d.is_system,
               d.delete_enabled, d.import_enabled, d.sort_order,
               (SELECT COUNT(*) FROM users u
                WHERE u.department_id = d.department_id) AS user_count
        FROM departments d
        {where}
        ORDER BY d.sort_order, d.department_name
        """,
        fetch_all=True,
    ) or []


def list_department_names(pipeline_only=False):
    return [d["department_name"] for d in list_departments(pipeline_only)]


def find_department(name=None, department_id=None):
    if department_id is not None:
        return run_query(
            "SELECT department_id, department_name, is_pipeline FROM departments "
            "WHERE department_id = %s",
            (department_id,),
            fetch_one=True,
        )
    name = (name or "").strip()
    if not name:
        return None
    return run_query(
        "SELECT department_id, department_name, is_pipeline FROM departments "
        "WHERE department_name = %s",
        (name,),
        fetch_one=True,
    )


def ensure_department(name, is_pipeline=False):
    """Create the department if it doesn't exist (optionally flagging it as a
    shot-pipeline department); return its row."""
    name = (name or "").strip()[:50]
    if not name:
        return None
    run_query(
        "INSERT INTO departments (department_name, is_pipeline) VALUES (%s, %s) "
        "ON DUPLICATE KEY UPDATE is_pipeline = GREATEST(is_pipeline, VALUES(is_pipeline))",
        (name, 1 if is_pipeline else 0),
    )
    return find_department(name)


def ensure_department_id_with_cursor(cursor, name, is_pipeline=False):
    """``ensure_department`` on a caller-owned cursor, for code that runs
    inside its own transaction (e.g. the shot import)."""
    name = (name or "").strip()[:50] or "Unassigned"
    cursor.execute(
        "INSERT INTO departments (department_name, is_pipeline) VALUES (%s, %s) "
        "ON DUPLICATE KEY UPDATE is_pipeline = GREATEST(is_pipeline, VALUES(is_pipeline))",
        (name, 1 if is_pipeline else 0),
    )
    cursor.execute(
        "SELECT department_id FROM departments WHERE department_name = %s", (name,)
    )
    return cursor.fetchone()["department_id"]


def role_id_with_cursor(cursor, name):
    cursor.execute("SELECT role_id FROM roles WHERE role_name = %s", (name,))
    row = cursor.fetchone()
    return row["role_id"] if row else None


# ─── Users ────────────────────────────────────────────────────────────────────

def fetch_user(user_id):
    """Full user row (with role / department names) or None."""
    return run_query(
        f"SELECT {USER_COLUMNS} FROM user_details WHERE user_id = %s",
        (user_id,),
        fetch_one=True,
    )


def email_in_use(email, exclude_user_id=None):
    if exclude_user_id:
        row = run_query(
            "SELECT 1 FROM users WHERE LOWER(email) = %s AND user_id <> %s",
            (email.lower(), exclude_user_id),
            fetch_one=True,
        )
    else:
        row = run_query(
            "SELECT 1 FROM users WHERE LOWER(email) = %s", (email.lower(),), fetch_one=True
        )
    return row is not None


def hash_password(password):
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def create_user(
    *,
    name,
    email,
    password,
    role_id,
    department_id,
    level=None,
    status="Active",
    phone=None,
    employee_id=None,
):
    """Insert a user (+ default settings row) and return the new user_id.
    Callers validate input and uniqueness first."""
    user_id = generate_prefixed_id("users", "user_id", "USR", 100)
    run_query(
        """
        INSERT INTO users
            (user_id, name, email, role_id, department_id, password_hash,
             level, status, avatar, phone, employee_id_ext)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            user_id,
            name,
            email.lower(),
            role_id,
            department_id,
            hash_password(password),
            level,
            status,
            initials(name),
            phone,
            employee_id,
        ),
    )
    run_query("INSERT IGNORE INTO user_settings (user_id) VALUES (%s)", (user_id,))
    return user_id


def serialize_user(row):
    """Public JSON shape of a user (no password hash)."""
    if not row:
        return None
    created = row.get("created_at")
    return {
        "userId": row["user_id"],
        "name": row["name"],
        "email": row.get("email"),
        "roleId": row.get("role_id"),
        "role": row.get("role"),
        "departmentId": row.get("department_id"),
        "department": row.get("department"),
        "level": row.get("level"),
        "status": row.get("status"),
        "avatar": row.get("avatar"),
        "phone": row.get("phone"),
        "employeeId": row.get("employee_id_ext"),
        "createdAt": created.isoformat() if hasattr(created, "isoformat") else created,
    }
