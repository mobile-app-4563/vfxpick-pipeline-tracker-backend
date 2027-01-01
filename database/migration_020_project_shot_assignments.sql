-- ============================================================
-- Migration 020: Projects assignments on top of Production rows,
--                package grouping repair, Title Case tasks
--
-- XAMPP / phpMyAdmin: select the application database, then import this
-- file. The backend also runs it on startup (database/migrations), once.
-- Re-running it is safe. No production row is removed.
--
-- WHAT IT DOES
-- * project_shot_assignments: what the Projects module adds to a Production
--   row (artist, level, dates, mandays, ...). One production row can have
--   several assignments, one per artist. The shot's own data (client, show,
--   frames, ...) is never copied here; it is read live from production_grid.
--   Deleting the production row deletes its assignments.
-- * Package repair: a row whose Client / Show names another package than the
--   one it sits in (e.g. Depend_Pkg_1 rows under Dawn_Pkg_1) moves to the
--   package of its own Client + Show. Blank Client / Show is left alone.
-- * production_grid.tasks: "ROTO" -> "Roto" for the usual single tasks. Other
--   spellings are title-cased by the backend when read and saved.
-- ============================================================

-- ── project_shot_assignments ─────────────────────────────────
-- pm_row_id must have exactly the type and collation of
-- production_grid.grid_id, which depends on how the database was created.
SET @m020_collation := (
    SELECT CONCAT('CHARACTER SET ', CHARACTER_SET_NAME, ' COLLATE ', COLLATION_NAME)
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'production_grid'
       AND COLUMN_NAME = 'grid_id'
);
SET @m020_type := (
    SELECT COLUMN_TYPE
      FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'production_grid'
       AND COLUMN_NAME = 'grid_id'
);
SET @m020_sql := CONCAT(
    'CREATE TABLE IF NOT EXISTS project_shot_assignments (',
    ' id               CHAR(36)      NOT NULL PRIMARY KEY,',
    ' pm_row_id        ', @m020_type, ' ', @m020_collation, ' NOT NULL,',
    ' assignment_order INT           NOT NULL DEFAULT 1,',
    ' artist_name      VARCHAR(150)  DEFAULT NULL,',
    ' level_of_shot    VARCHAR(120)  DEFAULT NULL,',
    ' starting_date    DATE          DEFAULT NULL,',
    ' complete_date    DATE          DEFAULT NULL,',
    ' mandays          DECIMAL(8,2)  DEFAULT NULL,',
    ' comments         TEXT          DEFAULT NULL,',
    ' complexity       VARCHAR(120)  DEFAULT NULL,',
    ' department       VARCHAR(120)  DEFAULT NULL,',
    ' support          VARCHAR(120)  DEFAULT NULL,',
    ' status           VARCHAR(120)  DEFAULT NULL,',
    ' uploaded_on      DATE          DEFAULT NULL,',
    ' deleted_at       TIMESTAMP     NULL DEFAULT NULL,',
    ' created_at       TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,',
    ' updated_at       TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP',
    '                                ON UPDATE CURRENT_TIMESTAMP,',
    ' created_by       VARCHAR(20)   DEFAULT NULL,',
    ' INDEX idx_psa_row_order (pm_row_id, assignment_order),',
    ' CONSTRAINT fk_psa_production_row FOREIGN KEY (pm_row_id)',
    '   REFERENCES production_grid (grid_id) ON DELETE CASCADE',
    ') ENGINE=InnoDB DEFAULT CHARSET=utf8mb4'
);
PREPARE m020_stmt FROM @m020_sql;
EXECUTE m020_stmt;
DEALLOCATE PREPARE m020_stmt;

-- ── Package repair 1: rows that sit in the wrong package ─────
DROP TEMPORARY TABLE IF EXISTS m020_moves;
CREATE TEMPORARY TABLE m020_moves AS
SELECT g.grid_id,
       g.package_id AS old_package_id,
       COALESCE(NULLIF(TRIM(g.client_name), ''), TRIM(p.client_name), '') AS client_name,
       COALESCE(NULLIF(TRIM(g.show_name), ''), TRIM(p.package_name), '') AS package_name
  FROM production_grid g
  JOIN production_packages p ON p.id = g.package_id
 WHERE (TRIM(COALESCE(g.client_name, '')) <> ''
        AND TRIM(g.client_name) <> TRIM(COALESCE(p.client_name, '')))
    OR (TRIM(COALESCE(g.show_name, '')) <> ''
        AND TRIM(g.show_name) <> TRIM(COALESCE(p.package_name, '')));

-- ── Package repair 2: packages those rows need ───────────────
INSERT INTO production_packages
    (client_name, package_name, received_date, coordinator, month, client_for_ref)
SELECT m.client_name, m.package_name,
       MIN(g.shots_received_date),
       MIN(NULLIF(TRIM(g.coordinator), '')),
       MIN(NULLIF(TRIM(g.month), '')),
       MIN(NULLIF(TRIM(g.client_for_ref), ''))
  FROM m020_moves m
  JOIN production_grid g ON g.grid_id = m.grid_id
 WHERE NOT EXISTS (
        SELECT 1 FROM production_packages p
         WHERE p.client_name = m.client_name AND p.package_name = m.package_name
   )
 GROUP BY m.client_name, m.package_name
 ORDER BY MIN(CAST(SUBSTRING(g.grid_id, 5) AS UNSIGNED));

-- ── Package repair 3: move them behind the package's own rows ─
UPDATE production_grid g
  JOIN m020_moves m ON m.grid_id = g.grid_id
  JOIN (
        SELECT client_name, package_name, MAX(id) AS id
          FROM production_packages
         GROUP BY client_name, package_name
       ) p
    ON p.client_name = m.client_name AND p.package_name = m.package_name
   SET g.package_id = p.id,
       g.s_no = 1000000 + COALESCE(g.s_no, 0),
       g.updated_at = g.updated_at;

-- ── Package repair 4: S.No back to 1..N in every package ─────
UPDATE production_grid g
  JOIN (
        SELECT grid_id,
               ROW_NUMBER() OVER (
                   PARTITION BY package_id
                   ORDER BY s_no IS NULL, s_no, CAST(SUBSTRING(grid_id, 5) AS UNSIGNED)
               ) AS new_sno
          FROM production_grid
         WHERE package_id IS NOT NULL
       ) n ON n.grid_id = g.grid_id
   SET g.s_no = n.new_sno,
       g.updated_at = g.updated_at
 WHERE g.s_no IS NULL OR g.s_no <> n.new_sno;

-- ── Package repair 5: packages that lost all their rows ──────
DELETE FROM production_packages
 WHERE id IN (SELECT old_package_id FROM m020_moves)
   AND NOT EXISTS (
        SELECT 1 FROM production_grid g WHERE g.package_id = production_packages.id
   );

UPDATE production_packages p
  JOIN (
        SELECT package_id, MIN(shots_received_date) AS received_date
          FROM production_grid
         WHERE package_id IS NOT NULL
         GROUP BY package_id
       ) r ON r.package_id = p.id
   SET p.received_date = r.received_date
 WHERE NOT (p.received_date <=> r.received_date);

DROP TEMPORARY TABLE IF EXISTS m020_moves;

-- ── Title Case tasks ─────────────────────────────────────────
UPDATE production_grid
   SET tasks = CASE UPPER(TRIM(tasks))
           WHEN 'ROTO' THEN 'Roto'
           WHEN 'PAINT' THEN 'Paint'
           WHEN 'MM' THEN 'MM'
           WHEN 'COMP' THEN 'Comp'
           WHEN 'CGI' THEN 'CGI'
           WHEN 'CAMERA TRACK' THEN 'Camera Track'
           WHEN 'OBJECT TRACK' THEN 'Object Track'
           ELSE tasks
       END,
       updated_at = updated_at
 WHERE UPPER(TRIM(tasks)) IN
       ('ROTO', 'PAINT', 'MM', 'COMP', 'CGI', 'CAMERA TRACK', 'OBJECT TRACK');

-- ── Record the migration ─────────────────────────────────────
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    VARCHAR(80) PRIMARY KEY,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO schema_migrations (version) VALUES ('020_project_shot_assignments');
