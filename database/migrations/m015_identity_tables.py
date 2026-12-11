"""Migration 015: move identity and access data to numeric IDs."""

VERSION = "015_identity_tables"
_CI = "utf8mb4_unicode_ci"

_SYSTEM_ROLES = [
    ("Admin", 10),
    ("Production", 20),
    ("Management", 30),
    ("Supervisor", 40),
    ("Team Lead", 50),
    ("Artist", 60),
]

_SYSTEM_DEPARTMENTS = [
    ("ROTO", 1, 10),
    ("PAINT", 1, 20),
    ("MM", 1, 30),
    ("COMP", 1, 40),
    ("Production", 0, 50),
    ("Management", 0, 60),
]

_MENUS = [
    ("/home", "Home", 10),
    ("/dashboard", "Dashboard", 20),
    ("/bidding", "Bidding", 30),
    ("/projects", "Projects", 40),
    ("/production-management", "Production Management", 50),
    ("/assets", "Assets", 60),
    ("/tasks", "Tasks", 70),
    ("/review", "Review", 80),
    ("/feedback", "Feedback", 90),
    ("/reports", "Reports", 100),
    ("/teams", "Teams", 110),
    ("/notifications", "Notifications", 120),
    ("/user-management", "User Management", 130),
    ("/hrms", "HRMS", 140),
    ("/access-provider", "Access Provider", 150),
    ("/inventory", "Inventory", 160),
    ("/profile", "My Profile", 170),
    ("/audit-logs", "Audit Logs", 180),
]

_ROUTE_SQL = (
    "CASE TRIM(l.route) "
    "WHEN '/register' THEN '/user-management' "
    "WHEN '/user-register' THEN '/user-management' "
    "ELSE TRIM(l.route) END"
)


def _table_exists(c, table):
    c.execute(
        "SELECT 1 FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
        (table,),
    )
    return c.fetchone() is not None


def _column_exists(c, table, column):
    c.execute(
        "SELECT 1 FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
        (table, column),
    )
    return c.fetchone() is not None


def _constraint_exists(c, table, name):
    c.execute(
        "SELECT 1 FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
        "AND CONSTRAINT_NAME = %s",
        (table, name),
    )
    return c.fetchone() is not None


def _create_master_tables(c):
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS roles (
            role_id     INT AUTO_INCREMENT PRIMARY KEY,
            role_name   VARCHAR(50)  NOT NULL,
            description VARCHAR(255) DEFAULT NULL,
            is_system   TINYINT(1)   NOT NULL DEFAULT 0,
            sort_order  INT          NOT NULL DEFAULT 1000,
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY uk_roles_name (role_name)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS departments (
            department_id   INT AUTO_INCREMENT PRIMARY KEY,
            department_name VARCHAR(50) NOT NULL,
            is_pipeline     TINYINT(1)  NOT NULL DEFAULT 0,
            is_system       TINYINT(1)  NOT NULL DEFAULT 0,
            delete_enabled  TINYINT(1)  DEFAULT NULL,
            import_enabled  TINYINT(1)  DEFAULT NULL,
            sort_order      INT         NOT NULL DEFAULT 1000,
            created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY uk_departments_name (department_name)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS menus (
            menu_id    INT AUTO_INCREMENT PRIMARY KEY,
            route      VARCHAR(100) NOT NULL,
            label      VARCHAR(100) NOT NULL,
            sort_order INT          NOT NULL DEFAULT 1000,
            is_active  TINYINT(1)   NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uk_menus_route (route)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )


def _seed_masters(c):
    for name, order in _SYSTEM_ROLES:
        c.execute(
            "INSERT INTO roles (role_name, is_system, sort_order) VALUES (%s, 1, %s) "
            "ON DUPLICATE KEY UPDATE is_system = 1, sort_order = VALUES(sort_order)",
            (name, order),
        )
    for name, is_pipeline, order in _SYSTEM_DEPARTMENTS:
        c.execute(
            "INSERT INTO departments (department_name, is_pipeline, is_system, sort_order) "
            "VALUES (%s, %s, 1, %s) "
            "ON DUPLICATE KEY UPDATE is_system = 1, "
            "is_pipeline = GREATEST(is_pipeline, VALUES(is_pipeline)), "
            "sort_order = VALUES(sort_order)",
            (name, is_pipeline, order),
        )
    for route, label, order in _MENUS:
        c.execute(
            "INSERT INTO menus (route, label, sort_order) VALUES (%s, %s, %s) "
            "ON DUPLICATE KEY UPDATE label = VALUES(label), sort_order = VALUES(sort_order)",
            (route, label, order),
        )


def _backfill_masters(c):
    if _table_exists(c, "app_option_values"):
        c.execute(
            "INSERT IGNORE INTO roles (role_name) "
            "SELECT DISTINCT LEFT(TRIM(value), 50) FROM app_option_values "
            "WHERE category = 'role' AND TRIM(value) <> ''"
        )
        c.execute(
            "INSERT IGNORE INTO departments (department_name) "
            "SELECT DISTINCT LEFT(TRIM(value), 50) FROM app_option_values "
            "WHERE category = 'department' AND TRIM(value) <> ''"
        )
        c.execute(
            "INSERT INTO departments (department_name, is_pipeline) "
            "SELECT DISTINCT LEFT(TRIM(value), 50), 1 FROM app_option_values "
            "WHERE category = 'pipelineDepartment' AND TRIM(value) <> '' "
            "ON DUPLICATE KEY UPDATE is_pipeline = 1"
        )

    if _column_exists(c, "users", "role"):
        c.execute(
            "INSERT IGNORE INTO roles (role_name) "
            "SELECT DISTINCT LEFT(TRIM(role), 50) FROM users WHERE TRIM(role) <> ''"
        )
    if _column_exists(c, "users", "department"):
        c.execute(
            "INSERT IGNORE INTO departments (department_name) "
            "SELECT DISTINCT LEFT(TRIM(department), 50) FROM users "
            "WHERE TRIM(department) <> ''"
        )

    for table, column, master, name_col in (
        ("role_menu_permissions", "role", "roles", "role_name"),
        ("role_menu_permissions_legacy_015", "role", "roles", "role_name"),
        ("department_menu_permissions", "department", "departments", "department_name"),
        (
            "department_menu_permissions_legacy_015",
            "department",
            "departments",
            "department_name",
        ),
    ):
        if _column_exists(c, table, column):
            c.execute(
                f"INSERT IGNORE INTO {master} ({name_col}) "
                f"SELECT DISTINCT LEFT(TRIM({column}), 50) FROM {table} "
                f"WHERE TRIM({column}) <> ''"
            )


def _move_department_switches(c):
    if not _table_exists(c, "app_settings"):
        return
    for prefix, column in (
        ("delete_enabled_", "delete_enabled"),
        ("import_enabled_", "import_enabled"),
    ):
        c.execute(
            f"UPDATE departments d JOIN app_settings s "
            f"ON s.setting_key = CONCAT(%s, UPPER(d.department_name)) COLLATE {_CI} "
            f"SET d.{column} = IF(s.setting_value = '0', 0, 1)",
            (prefix,),
        )
    c.execute(
        "DELETE FROM app_settings WHERE setting_key LIKE %s OR setting_key LIKE %s",
        (r"delete\_enabled\_%", r"import\_enabled\_%"),
    )


def _convert_users(c):
    if not _column_exists(c, "users", "role_id"):
        c.execute("ALTER TABLE users ADD COLUMN role_id INT NULL AFTER email")
    if not _column_exists(c, "users", "department_id"):
        c.execute("ALTER TABLE users ADD COLUMN department_id INT NULL AFTER role_id")

    has_role = _column_exists(c, "users", "role")
    has_department = _column_exists(c, "users", "department")

    if (has_role or has_department) and not _table_exists(
        c, "users_role_department_backup_015"
    ):
        role_expr = "role" if has_role else "NULL"
        dept_expr = "department" if has_department else "NULL"
        c.execute(
            "CREATE TABLE users_role_department_backup_015 AS "
            f"SELECT user_id, {role_expr} AS role, {dept_expr} AS department, "
            "NOW() AS backed_up_at FROM users"
        )

    if has_role:
        c.execute(
            f"UPDATE users u JOIN roles r ON r.role_name = TRIM(u.role) COLLATE {_CI} "
            "SET u.role_id = r.role_id WHERE u.role_id IS NULL"
        )
    if has_department:
        c.execute(
            "UPDATE users u JOIN departments d "
            f"ON d.department_name = TRIM(u.department) COLLATE {_CI} "
            "SET u.department_id = d.department_id WHERE u.department_id IS NULL"
        )

    c.execute(
        "UPDATE users SET role_id = (SELECT role_id FROM roles WHERE role_name = 'Artist') "
        "WHERE role_id IS NULL"
    )
    c.execute("SELECT 1 FROM users WHERE department_id IS NULL LIMIT 1")
    if c.fetchone():
        c.execute("INSERT IGNORE INTO departments (department_name) VALUES ('Unassigned')")
        c.execute(
            "UPDATE users SET department_id = "
            "(SELECT department_id FROM departments WHERE department_name = 'Unassigned') "
            "WHERE department_id IS NULL"
        )

    c.execute(
        "ALTER TABLE users MODIFY role_id INT NOT NULL, "
        "MODIFY department_id INT NOT NULL"
    )
    if not _constraint_exists(c, "users", "fk_users_role"):
        c.execute(
            "ALTER TABLE users ADD CONSTRAINT fk_users_role FOREIGN KEY (role_id) "
            "REFERENCES roles (role_id) ON UPDATE CASCADE ON DELETE RESTRICT"
        )
    if not _constraint_exists(c, "users", "fk_users_department"):
        c.execute(
            "ALTER TABLE users ADD CONSTRAINT fk_users_department "
            "FOREIGN KEY (department_id) REFERENCES departments (department_id) "
            "ON UPDATE CASCADE ON DELETE RESTRICT"
        )

    if has_role:
        c.execute("ALTER TABLE users DROP COLUMN role")
    if has_department:
        c.execute("ALTER TABLE users DROP COLUMN department")


def _convert_permissions(c, table, name_col, master, id_col, master_name_col, fk_prefix):
    legacy = f"{table}_legacy_015"
    if _column_exists(c, table, name_col):
        if _table_exists(c, legacy):
            raise RuntimeError(
                f"Both {table} (old shape) and {legacy} exist; resolve manually."
            )
        c.execute(f"RENAME TABLE {table} TO {legacy}")

    c.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {table} (
            id         INT AUTO_INCREMENT PRIMARY KEY,
            {id_col}   INT        NOT NULL,
            menu_id    INT        NOT NULL,
            is_allowed TINYINT(1) NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY uk_{fk_prefix}_menu ({id_col}, menu_id),
            KEY idx_{fk_prefix}_menu (menu_id),
            CONSTRAINT fk_{fk_prefix}_owner FOREIGN KEY ({id_col})
                REFERENCES {master} ({id_col}) ON DELETE CASCADE ON UPDATE CASCADE,
            CONSTRAINT fk_{fk_prefix}_menu FOREIGN KEY (menu_id)
                REFERENCES menus (menu_id) ON DELETE CASCADE ON UPDATE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )

    if _column_exists(c, legacy, name_col):
        c.execute(
            f"INSERT IGNORE INTO {table} ({id_col}, menu_id, is_allowed) "
            f"SELECT o.{id_col}, m.menu_id, l.is_allowed FROM {legacy} l "
            f"JOIN {master} o ON o.{master_name_col} = TRIM(l.{name_col}) COLLATE {_CI} "
            f"JOIN menus m ON m.route = ({_ROUTE_SQL}) COLLATE {_CI}"
        )


def _retire_option_categories(c):
    if _table_exists(c, "app_option_values"):
        c.execute(
            "DELETE FROM app_option_values "
            "WHERE category IN ('role', 'department', 'pipelineDepartment')"
        )


def _create_user_view(c):
    c.execute(
        """
        CREATE OR REPLACE VIEW user_details AS
        SELECT u.user_id, u.name, u.email,
               u.role_id, r.role_name AS role,
               u.department_id, d.department_name AS department,
               u.password_hash, u.level, u.status, u.avatar, u.phone,
               u.employee_id_ext, u.created_at, u.updated_at
        FROM users u
        JOIN roles r ON r.role_id = u.role_id
        JOIN departments d ON d.department_id = u.department_id
        """
    )


def apply(c):
    _create_master_tables(c)
    _seed_masters(c)
    _backfill_masters(c)
    _move_department_switches(c)
    _convert_users(c)
    _convert_permissions(
        c, "role_menu_permissions", "role", "roles", "role_id", "role_name", "rmp"
    )
    _convert_permissions(
        c,
        "department_menu_permissions",
        "department",
        "departments",
        "department_id",
        "department_name",
        "dmp",
    )
    _retire_option_categories(c)
    _create_user_view(c)
