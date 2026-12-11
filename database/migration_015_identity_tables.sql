-- Migration 015: migrate identity and access data to numeric IDs.
--
-- XAMPP / phpMyAdmin:
--   1. Select the existing application database before importing this file.
--   2. Import this file as SQL. It does not create or select a database.
--   3. Keep a database backup before running it.
--
-- This script supports the legacy text-based schema and the new schema. It
-- keeps the old user role/department and permission tables as backup tables,
-- and records the migration in schema_migrations when it completes.
-- Re-running the file is safe.

CREATE TABLE IF NOT EXISTS roles (
    role_id     INT AUTO_INCREMENT PRIMARY KEY,
    role_name   VARCHAR(50)  NOT NULL,
    description VARCHAR(255) DEFAULT NULL,
    is_system   TINYINT(1)   NOT NULL DEFAULT 0,
    sort_order  INT          NOT NULL DEFAULT 1000,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_roles_name (role_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS menus (
    menu_id    INT AUTO_INCREMENT PRIMARY KEY,
    route      VARCHAR(100) NOT NULL,
    label      VARCHAR(100) NOT NULL,
    sort_order INT          NOT NULL DEFAULT 1000,
    is_active  TINYINT(1)   NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_menus_route (route)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT INTO roles (role_name, is_system, sort_order) VALUES
    ('Admin', 1, 10),
    ('Production', 1, 20),
    ('Management', 1, 30),
    ('Supervisor', 1, 40),
    ('Team Lead', 1, 50),
    ('Artist', 1, 60)
ON DUPLICATE KEY UPDATE
    is_system = 1,
    sort_order = VALUES(sort_order);

INSERT INTO departments (department_name, is_pipeline, is_system, sort_order) VALUES
    ('ROTO', 1, 1, 10),
    ('PAINT', 1, 1, 20),
    ('MM', 1, 1, 30),
    ('COMP', 1, 1, 40),
    ('Production', 0, 1, 50),
    ('Management', 0, 1, 60)
ON DUPLICATE KEY UPDATE
    is_system = 1,
    is_pipeline = GREATEST(is_pipeline, VALUES(is_pipeline)),
    sort_order = VALUES(sort_order);

INSERT INTO menus (route, label, sort_order) VALUES
    ('/home', 'Home', 10),
    ('/dashboard', 'Dashboard', 20),
    ('/bidding', 'Bidding', 30),
    ('/projects', 'Projects', 40),
    ('/production-management', 'Production Management', 50),
    ('/assets', 'Assets', 60),
    ('/tasks', 'Tasks', 70),
    ('/review', 'Review', 80),
    ('/feedback', 'Feedback', 90),
    ('/reports', 'Reports', 100),
    ('/teams', 'Teams', 110),
    ('/notifications', 'Notifications', 120),
    ('/user-management', 'User Management', 130),
    ('/hrms', 'HRMS', 140),
    ('/access-provider', 'Access Provider', 150),
    ('/inventory', 'Inventory', 160),
    ('/profile', 'My Profile', 170),
    ('/audit-logs', 'Audit Logs', 180)
ON DUPLICATE KEY UPDATE
    label = VALUES(label),
    sort_order = VALUES(sort_order);

DELIMITER $$

DROP PROCEDURE IF EXISTS apply_m015_identity_tables$$

CREATE PROCEDURE apply_m015_identity_tables()
BEGIN
    DECLARE v_has_column INT DEFAULT 0;
    DECLARE v_has_table INT DEFAULT 0;
    DECLARE v_has_constraint INT DEFAULT 0;
    DECLARE v_has_role INT DEFAULT 0;
    DECLARE v_has_department INT DEFAULT 0;
    DECLARE v_sql LONGTEXT;

    -- Preserve every role and department name before the old columns/tables
    -- are renamed or removed.
    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'app_option_values'
       AND COLUMN_NAME = 'value';
    IF v_has_column > 0 THEN
        SET @m015_sql = 'INSERT IGNORE INTO roles (role_name) SELECT DISTINCT LEFT(TRIM(value), 50) FROM app_option_values WHERE category = ''role'' AND TRIM(value) <> ''''';
        PREPARE m015_stmt FROM @m015_sql;
        EXECUTE m015_stmt;
        DEALLOCATE PREPARE m015_stmt;
        SET @m015_sql = 'INSERT IGNORE INTO departments (department_name) SELECT DISTINCT LEFT(TRIM(value), 50) FROM app_option_values WHERE category = ''department'' AND TRIM(value) <> ''''';
        PREPARE m015_stmt FROM @m015_sql;
        EXECUTE m015_stmt;
        DEALLOCATE PREPARE m015_stmt;
        SET @m015_sql = 'INSERT INTO departments (department_name, is_pipeline) SELECT DISTINCT LEFT(TRIM(value), 50), 1 FROM app_option_values WHERE category = ''pipelineDepartment'' AND TRIM(value) <> '''' ON DUPLICATE KEY UPDATE is_pipeline = 1';
        PREPARE m015_stmt FROM @m015_sql;
        EXECUTE m015_stmt;
        DEALLOCATE PREPARE m015_stmt;
    END IF;

    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users'
       AND COLUMN_NAME = 'role';
    IF v_has_column > 0 THEN
        INSERT IGNORE INTO roles (role_name)
        SELECT DISTINCT LEFT(TRIM(role), 50)
          FROM users
         WHERE TRIM(role) <> '';
    END IF;

    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users'
       AND COLUMN_NAME = 'department';
    IF v_has_column > 0 THEN
        INSERT IGNORE INTO departments (department_name)
        SELECT DISTINCT LEFT(TRIM(department), 50)
          FROM users
         WHERE TRIM(department) <> '';
    END IF;

    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'role_menu_permissions'
       AND COLUMN_NAME = 'role';
    IF v_has_column > 0 THEN
        INSERT IGNORE INTO roles (role_name)
        SELECT DISTINCT LEFT(TRIM(role), 50)
          FROM role_menu_permissions
         WHERE TRIM(role) <> '';
    END IF;

    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'role_menu_permissions_legacy_015'
       AND COLUMN_NAME = 'role';
    IF v_has_column > 0 THEN
        INSERT IGNORE INTO roles (role_name)
        SELECT DISTINCT LEFT(TRIM(role), 50)
          FROM role_menu_permissions_legacy_015
         WHERE TRIM(role) <> '';
    END IF;

    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'department_menu_permissions'
       AND COLUMN_NAME = 'department';
    IF v_has_column > 0 THEN
        INSERT IGNORE INTO departments (department_name)
        SELECT DISTINCT LEFT(TRIM(department), 50)
          FROM department_menu_permissions
         WHERE TRIM(department) <> '';
    END IF;

    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'department_menu_permissions_legacy_015'
       AND COLUMN_NAME = 'department';
    IF v_has_column > 0 THEN
        INSERT IGNORE INTO departments (department_name)
        SELECT DISTINCT LEFT(TRIM(department), 50)
          FROM department_menu_permissions_legacy_015
         WHERE TRIM(department) <> '';
    END IF;

    -- Move per-department switches from app_settings to departments.
    SELECT COUNT(*) INTO v_has_table
      FROM information_schema.TABLES
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'app_settings';
    IF v_has_table > 0 THEN
        UPDATE departments d
        JOIN app_settings s
          ON s.setting_key = CONCAT('delete_enabled_', UPPER(d.department_name))
             COLLATE utf8mb4_unicode_ci
           SET d.delete_enabled = IF(s.setting_value = '0', 0, 1);
        UPDATE departments d
        JOIN app_settings s
          ON s.setting_key = CONCAT('import_enabled_', UPPER(d.department_name))
             COLLATE utf8mb4_unicode_ci
           SET d.import_enabled = IF(s.setting_value = '0', 0, 1);
        DELETE FROM app_settings
         WHERE LEFT(setting_key, 15) = 'delete_enabled_'
            OR LEFT(setting_key, 15) = 'import_enabled_';
    END IF;

    -- Add ID columns without assuming the users table's current shape.
    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users'
       AND COLUMN_NAME = 'role_id';
    IF v_has_column = 0 THEN
        ALTER TABLE users ADD COLUMN role_id INT NULL AFTER email;
    END IF;

    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users'
       AND COLUMN_NAME = 'department_id';
    IF v_has_column = 0 THEN
        ALTER TABLE users ADD COLUMN department_id INT NULL AFTER role_id;
    END IF;

    SELECT COUNT(*) INTO v_has_role
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users'
       AND COLUMN_NAME = 'role';
    SELECT COUNT(*) INTO v_has_department
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users'
       AND COLUMN_NAME = 'department';

    IF (v_has_role > 0 OR v_has_department > 0) THEN
        SELECT COUNT(*) INTO v_has_table
          FROM information_schema.TABLES
         WHERE TABLE_SCHEMA = DATABASE()
           AND TABLE_NAME = 'users_role_department_backup_015';
        IF v_has_table = 0 THEN
            SET v_sql = CONCAT(
                'CREATE TABLE users_role_department_backup_015 AS SELECT user_id, ',
                IF(v_has_role > 0, 'role', 'NULL'),
                ' AS role, ',
                IF(v_has_department > 0, 'department', 'NULL'),
                ' AS department, NOW() AS backed_up_at FROM users'
            );
            SET @m015_sql = v_sql;
            PREPARE m015_stmt FROM @m015_sql;
            EXECUTE m015_stmt;
            DEALLOCATE PREPARE m015_stmt;
        END IF;
    END IF;

    IF v_has_role > 0 THEN
        UPDATE users u
        JOIN roles r
          ON r.role_name = TRIM(u.role) COLLATE utf8mb4_unicode_ci
           SET u.role_id = r.role_id
         WHERE u.role_id IS NULL;
    END IF;
    IF v_has_department > 0 THEN
        UPDATE users u
        JOIN departments d
          ON d.department_name = TRIM(u.department) COLLATE utf8mb4_unicode_ci
           SET u.department_id = d.department_id
         WHERE u.department_id IS NULL;
    END IF;

    UPDATE users
       SET role_id = (SELECT role_id FROM roles WHERE role_name = 'Artist' LIMIT 1)
     WHERE role_id IS NULL;

    SELECT COUNT(*) INTO v_has_table
      FROM users
     WHERE department_id IS NULL;
    IF v_has_table > 0 THEN
        INSERT IGNORE INTO departments (department_name) VALUES ('Unassigned');
        UPDATE users
           SET department_id = (
               SELECT department_id FROM departments
                WHERE department_name = 'Unassigned' LIMIT 1
           )
         WHERE department_id IS NULL;
    END IF;

    ALTER TABLE users
        MODIFY COLUMN role_id INT NOT NULL,
        MODIFY COLUMN department_id INT NOT NULL;

    SELECT COUNT(*) INTO v_has_constraint
      FROM information_schema.TABLE_CONSTRAINTS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users'
       AND CONSTRAINT_NAME = 'fk_users_role';
    IF v_has_constraint = 0 THEN
        ALTER TABLE users
            ADD CONSTRAINT fk_users_role FOREIGN KEY (role_id)
            REFERENCES roles (role_id)
            ON UPDATE CASCADE ON DELETE RESTRICT;
    END IF;

    SELECT COUNT(*) INTO v_has_constraint
      FROM information_schema.TABLE_CONSTRAINTS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users'
       AND CONSTRAINT_NAME = 'fk_users_department';
    IF v_has_constraint = 0 THEN
        ALTER TABLE users
            ADD CONSTRAINT fk_users_department FOREIGN KEY (department_id)
            REFERENCES departments (department_id)
            ON UPDATE CASCADE ON DELETE RESTRICT;
    END IF;

    IF v_has_role > 0 THEN
        ALTER TABLE users DROP COLUMN role;
    END IF;
    IF v_has_department > 0 THEN
        ALTER TABLE users DROP COLUMN department;
    END IF;

    -- Rename legacy permission tables before creating the ID-based tables.
    SELECT COUNT(*) INTO v_has_role
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'role_menu_permissions' AND COLUMN_NAME = 'role';
    SELECT COUNT(*) INTO v_has_table
      FROM information_schema.TABLES
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'role_menu_permissions_legacy_015';
    IF v_has_role > 0 AND v_has_table > 0 THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Both old role_menu_permissions and its legacy backup exist; resolve manually.';
    ELSEIF v_has_role > 0 THEN
        RENAME TABLE role_menu_permissions TO role_menu_permissions_legacy_015;
    END IF;

    SELECT COUNT(*) INTO v_has_department
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'department_menu_permissions'
       AND COLUMN_NAME = 'department';
    SELECT COUNT(*) INTO v_has_table
      FROM information_schema.TABLES
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'department_menu_permissions_legacy_015';
    IF v_has_department > 0 AND v_has_table > 0 THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Both old department_menu_permissions and its legacy backup exist; resolve manually.';
    ELSEIF v_has_department > 0 THEN
        RENAME TABLE department_menu_permissions
            TO department_menu_permissions_legacy_015;
    END IF;

    CREATE TABLE IF NOT EXISTS role_menu_permissions (
        id         INT AUTO_INCREMENT PRIMARY KEY,
        role_id    INT        NOT NULL,
        menu_id    INT        NOT NULL,
        is_allowed TINYINT(1) NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        UNIQUE KEY uk_rmp_menu (role_id, menu_id),
        KEY idx_rmp_menu (menu_id),
        CONSTRAINT fk_rmp_owner FOREIGN KEY (role_id)
            REFERENCES roles (role_id) ON DELETE CASCADE ON UPDATE CASCADE,
        CONSTRAINT fk_rmp_menu FOREIGN KEY (menu_id)
            REFERENCES menus (menu_id) ON DELETE CASCADE ON UPDATE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

    CREATE TABLE IF NOT EXISTS department_menu_permissions (
        id            INT AUTO_INCREMENT PRIMARY KEY,
        department_id INT        NOT NULL,
        menu_id       INT        NOT NULL,
        is_allowed    TINYINT(1) NOT NULL DEFAULT 1,
        created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        UNIQUE KEY uk_dmp_menu (department_id, menu_id),
        KEY idx_dmp_menu (menu_id),
        CONSTRAINT fk_dmp_owner FOREIGN KEY (department_id)
            REFERENCES departments (department_id) ON DELETE CASCADE ON UPDATE CASCADE,
        CONSTRAINT fk_dmp_menu FOREIGN KEY (menu_id)
            REFERENCES menus (menu_id) ON DELETE CASCADE ON UPDATE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

    -- Preserve permissions, including the legacy /register route alias.
    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'role_menu_permissions_legacy_015'
       AND COLUMN_NAME = 'role';
    IF v_has_column > 0 THEN
        INSERT IGNORE INTO role_menu_permissions (role_id, menu_id, is_allowed)
        SELECT r.role_id, m.menu_id, l.is_allowed
          FROM role_menu_permissions_legacy_015 l
          JOIN roles r
            ON r.role_name = TRIM(l.role) COLLATE utf8mb4_unicode_ci
          JOIN menus m
            ON m.route = (
                CASE TRIM(l.route)
                    WHEN '/register' THEN '/user-management'
                    WHEN '/user-register' THEN '/user-management'
                    ELSE TRIM(l.route)
                END
            ) COLLATE utf8mb4_unicode_ci;
    END IF;

    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'department_menu_permissions_legacy_015'
       AND COLUMN_NAME = 'department';
    IF v_has_column > 0 THEN
        INSERT IGNORE INTO department_menu_permissions
            (department_id, menu_id, is_allowed)
        SELECT d.department_id, m.menu_id, l.is_allowed
          FROM department_menu_permissions_legacy_015 l
          JOIN departments d
            ON d.department_name = TRIM(l.department) COLLATE utf8mb4_unicode_ci
          JOIN menus m
            ON m.route = (
                CASE TRIM(l.route)
                    WHEN '/register' THEN '/user-management'
                    WHEN '/user-register' THEN '/user-management'
                    ELSE TRIM(l.route)
                END
            ) COLLATE utf8mb4_unicode_ci;
    END IF;

    -- Remove role/department options only after values have been backfilled.
    SELECT COUNT(*) INTO v_has_column
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE()
       AND TABLE_NAME = 'app_option_values'
       AND COLUMN_NAME = 'category';
    IF v_has_column > 0 THEN
        DELETE FROM app_option_values
         WHERE category IN ('role', 'department', 'pipelineDepartment');
    END IF;

    CREATE OR REPLACE VIEW user_details AS
    SELECT u.user_id, u.name, u.email,
           u.role_id, r.role_name AS role,
           u.department_id, d.department_name AS department,
           u.password_hash, u.level, u.status, u.avatar, u.phone,
           u.employee_id_ext, u.created_at, u.updated_at
      FROM users u
      JOIN roles r ON r.role_id = u.role_id
      JOIN departments d ON d.department_id = u.department_id;

    CREATE TABLE IF NOT EXISTS schema_migrations (
        version    VARCHAR(80) PRIMARY KEY,
        applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

    INSERT IGNORE INTO schema_migrations (version)
    VALUES ('015_identity_tables');
END$$

CALL apply_m015_identity_tables()$$
DROP PROCEDURE apply_m015_identity_tables$$

DELIMITER ;
