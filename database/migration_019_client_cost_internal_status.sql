-- ============================================================
-- Migration 019: Client Approved Cost + Currency (production grid),
--                Internal Status + Uploaded on (shots),
--                Bidding menu renamed to Active Shows
--
-- XAMPP / phpMyAdmin: select the application database, then import this
-- file. The backend also runs it on startup (database/migrations), once.
-- Re-running it is safe. Nothing is dropped and no existing value changes.
--
-- WHAT IT DOES
-- * production_grid.client_approved_cost (TEXT)    - NULL for existing rows
-- * production_grid.currency (VARCHAR)             - NULL for existing rows
-- * shots.internal_status (VARCHAR)                - NULL for existing rows,
--   independent from shots.status (shown as "Client Status")
-- * shots.uploaded_on (DATE)                       - NULL for existing rows
-- * shots.status: ENUM of 4 values -> VARCHAR(120). The ENUM could not hold
--   "WIP" (or Bidding, Delivered, ...) although the application offers them.
--   Every stored value and the default stay the same.
-- * Seeds the default currencies. Users add more from the application.
-- * menus: relabels /bidding. The route is unchanged because role and
--   department permissions refer to it.
-- ============================================================

-- ── production_grid.client_approved_cost ─────────────────────
SET @m019_sql := IF(
    (SELECT COUNT(*) FROM information_schema.COLUMNS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'production_grid'
        AND COLUMN_NAME = 'client_approved_cost') = 0,
    'ALTER TABLE production_grid ADD COLUMN client_approved_cost TEXT DEFAULT NULL',
    'DO 0'
);
PREPARE m019_stmt FROM @m019_sql;
EXECUTE m019_stmt;
DEALLOCATE PREPARE m019_stmt;

-- ── production_grid.currency ─────────────────────────────────
SET @m019_sql := IF(
    (SELECT COUNT(*) FROM information_schema.COLUMNS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'production_grid'
        AND COLUMN_NAME = 'currency') = 0,
    'ALTER TABLE production_grid ADD COLUMN currency VARCHAR(50) DEFAULT NULL',
    'DO 0'
);
PREPARE m019_stmt FROM @m019_sql;
EXECUTE m019_stmt;
DEALLOCATE PREPARE m019_stmt;

-- ── shots.internal_status ────────────────────────────────────
SET @m019_sql := IF(
    (SELECT COUNT(*) FROM information_schema.COLUMNS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'shots'
        AND COLUMN_NAME = 'internal_status') = 0,
    'ALTER TABLE shots ADD COLUMN internal_status VARCHAR(120) DEFAULT NULL',
    'DO 0'
);
PREPARE m019_stmt FROM @m019_sql;
EXECUTE m019_stmt;
DEALLOCATE PREPARE m019_stmt;

-- ── shots.uploaded_on ────────────────────────────────────────
SET @m019_sql := IF(
    (SELECT COUNT(*) FROM information_schema.COLUMNS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'shots'
        AND COLUMN_NAME = 'uploaded_on') = 0,
    'ALTER TABLE shots ADD COLUMN uploaded_on DATE DEFAULT NULL',
    'DO 0'
);
PREPARE m019_stmt FROM @m019_sql;
EXECUTE m019_stmt;
DEALLOCATE PREPARE m019_stmt;

-- ── shots.status: ENUM -> VARCHAR (only while it is an ENUM) ─
SET @m019_sql := IF(
    (SELECT COUNT(*) FROM information_schema.COLUMNS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'shots'
        AND COLUMN_NAME = 'status' AND DATA_TYPE = 'enum') = 1,
    'ALTER TABLE shots MODIFY COLUMN status VARCHAR(120) NOT NULL DEFAULT ''Awaiting Approval''',
    'DO 0'
);
PREPARE m019_stmt FROM @m019_sql;
EXECUTE m019_stmt;
DEALLOCATE PREPARE m019_stmt;

-- ── Default currencies ───────────────────────────────────────
CREATE TABLE IF NOT EXISTS app_option_values (
    id          INT AUTO_INCREMENT PRIMARY KEY,
    category    VARCHAR(64)  NOT NULL,
    value       VARCHAR(120) NOT NULL,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_category_value (category, value),
    INDEX idx_category (category)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO app_option_values (category, value) VALUES
    ('currency', 'USD'),
    ('currency', 'Euro'),
    ('currency', 'INR'),
    ('currency', 'GBP');

-- ── Bidding -> Active Shows (label only) ─────────────────────
UPDATE menus SET label = 'Active Shows'
 WHERE route = '/bidding' AND label = 'Bidding';

-- ── Record the migration ─────────────────────────────────────
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    VARCHAR(80) PRIMARY KEY,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations (version) VALUES ('019_client_cost_internal_status');
