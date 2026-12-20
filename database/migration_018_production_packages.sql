-- ============================================================
-- Migration 018: packages and per-package S.No for the production grid
--
-- XAMPP / phpMyAdmin: select the application database, then import this
-- file. The backend also runs it on startup (database/migrations), once.
-- Re-running it is safe.
--
-- WHAT IT DOES
-- * Creates production_packages: one row per client delivery
--   (e.g. "14903_Brand2pt0_Pkg_1").
-- * Adds production_grid.package_id and production_grid.s_no.
--   grid_id stays the row's permanent identity (saves, history, deletes
--   all use it); s_no is only the row's 1..N display position inside its
--   package, so inserting a row between S.No 2 and 3 renumbers 3..N of
--   that package only.
-- * Backfills existing rows. They have no package yet, so one package is
--   made per Client + Show pair (trimmed, compared case-insensitively), and
--   rows are numbered 1..N inside it in the order they were entered
--   (created_at, then the GRID number, which follows the imported file's
--   line order). Only rows without a package / S.No are touched, and new
--   numbers continue after a package's existing S.No.
-- ============================================================

CREATE TABLE IF NOT EXISTS production_packages (
    id              INT AUTO_INCREMENT PRIMARY KEY,
    client_name     VARCHAR(150)    DEFAULT NULL,
    package_name    VARCHAR(200)    DEFAULT NULL,
    received_date   DATE            DEFAULT NULL,
    coordinator     VARCHAR(100)    DEFAULT NULL,
    month           VARCHAR(20)     DEFAULT NULL,
    client_for_ref  VARCHAR(100)    DEFAULT NULL,
    created_at      TIMESTAMP       DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP       DEFAULT CURRENT_TIMESTAMP
                                    ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_production_packages_name (client_name, package_name),
    INDEX idx_production_packages_received (received_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ── production_grid.package_id ───────────────────────────────
SET @m018_sql := IF(
    (SELECT COUNT(*) FROM information_schema.COLUMNS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'production_grid'
        AND COLUMN_NAME = 'package_id') = 0,
    'ALTER TABLE production_grid ADD COLUMN package_id INT DEFAULT NULL',
    'DO 0'
);
PREPARE m018_stmt FROM @m018_sql;
EXECUTE m018_stmt;
DEALLOCATE PREPARE m018_stmt;

-- ── production_grid.s_no ─────────────────────────────────────
SET @m018_sql := IF(
    (SELECT COUNT(*) FROM information_schema.COLUMNS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'production_grid'
        AND COLUMN_NAME = 's_no') = 0,
    'ALTER TABLE production_grid ADD COLUMN s_no INT DEFAULT NULL',
    'DO 0'
);
PREPARE m018_stmt FROM @m018_sql;
EXECUTE m018_stmt;
DEALLOCATE PREPARE m018_stmt;

-- ── index (package_id, s_no) ─────────────────────────────────
SET @m018_sql := IF(
    (SELECT COUNT(*) FROM information_schema.STATISTICS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'production_grid'
        AND INDEX_NAME = 'idx_production_grid_package_sno') = 0,
    'ALTER TABLE production_grid ADD INDEX idx_production_grid_package_sno (package_id, s_no)',
    'DO 0'
);
PREPARE m018_stmt FROM @m018_sql;
EXECUTE m018_stmt;
DEALLOCATE PREPARE m018_stmt;

-- ── Backfill 1: a package for every Client + Show without one ─
-- Oldest first, so newer packages get higher ids (the grid's tie-break).
INSERT INTO production_packages
    (client_name, package_name, received_date, coordinator, month, client_for_ref)
SELECT TRIM(COALESCE(g.client_name, '')),
       TRIM(COALESCE(g.show_name, '')),
       MIN(g.shots_received_date),
       MIN(NULLIF(TRIM(g.coordinator), '')),
       MIN(NULLIF(TRIM(g.month), '')),
       MIN(NULLIF(TRIM(g.client_for_ref), ''))
  FROM production_grid g
 WHERE g.package_id IS NULL
   AND NOT EXISTS (
        SELECT 1 FROM production_packages p
         WHERE p.client_name = TRIM(COALESCE(g.client_name, ''))
           AND p.package_name = TRIM(COALESCE(g.show_name, ''))
   )
 GROUP BY TRIM(COALESCE(g.client_name, '')), TRIM(COALESCE(g.show_name, ''))
 ORDER BY MIN(g.created_at), MIN(CAST(SUBSTRING(g.grid_id, 5) AS UNSIGNED));

-- ── Backfill 2: attach rows to their package ─────────────────
UPDATE production_grid g
  JOIN (
        SELECT client_name, package_name, MAX(id) AS id
          FROM production_packages
         GROUP BY client_name, package_name
       ) p
    ON p.client_name = TRIM(COALESCE(g.client_name, ''))
   AND p.package_name = TRIM(COALESCE(g.show_name, ''))
   SET g.package_id = p.id
 WHERE g.package_id IS NULL;

-- ── Backfill 3: S.No 1..N inside each package ────────────────
UPDATE production_grid g
  JOIN (
        SELECT x.grid_id,
               COALESCE(m.max_sno, 0) + ROW_NUMBER() OVER (
                   PARTITION BY x.package_id
                   ORDER BY x.created_at, CAST(SUBSTRING(x.grid_id, 5) AS UNSIGNED)
               ) AS new_sno
          FROM production_grid x
          LEFT JOIN (
                SELECT package_id, MAX(s_no) AS max_sno
                  FROM production_grid
                 WHERE s_no IS NOT NULL
                 GROUP BY package_id
               ) m ON m.package_id = x.package_id
         WHERE x.s_no IS NULL AND x.package_id IS NOT NULL
       ) n ON n.grid_id = g.grid_id
   SET g.s_no = n.new_sno;

-- ── Record the migration ─────────────────────────────────────
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    VARCHAR(80) PRIMARY KEY,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations (version) VALUES ('018_production_packages');
