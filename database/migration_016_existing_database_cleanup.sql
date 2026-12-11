-- Apply to an existing vfxpick_pipeline database that has completed
-- migration 015. Back up the database before importing this file.
--
-- This does not import demo data or replace application tables. It updates
-- the production grid status column to match the current full setup and
-- removes only migration recovery tables no longer needed at runtime.
-- Select vfxpick_pipeline in phpMyAdmin before importing this file.

ALTER TABLE production_grid
    MODIFY COLUMN status VARCHAR(120) DEFAULT NULL;

DROP TABLE IF EXISTS
    department_menu_permissions_legacy_015,
    production_grid_date_backup_013,
    role_menu_permissions_legacy_015,
    users_role_department_backup_015;
