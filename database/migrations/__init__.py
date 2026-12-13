"""Schema migrations that need data-aware backfill run from Python.

``run_pending_migrations()`` is called once from ``create_app()``. Every
migration is idempotent and recorded in ``schema_migrations``, so a restart is
a single cheap lookup.
"""

import logging

from database.connection import get_db

from . import m015_identity_tables
from . import m017_cell_change_history

log = logging.getLogger(__name__)

# Ordered list of (version, module). Append new migrations at the end.
_MIGRATIONS = [
    (m015_identity_tables.VERSION, m015_identity_tables),
    (m017_cell_change_history.VERSION, m017_cell_change_history),
]

# Serialises concurrent starts (Flask's debug reloader runs two processes).
_LOCK_NAME = "vfxpick_schema_migrations"


def _ensure_ledger(cursor):
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     VARCHAR(80) PRIMARY KEY,
            applied_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )


def _applied(cursor, version):
    cursor.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (version,))
    return cursor.fetchone() is not None


def run_pending_migrations():
    conn = get_db()
    cursor = conn.cursor(dictionary=True, buffered=True)
    try:
        cursor.execute("SELECT GET_LOCK(%s, 120) AS got", (_LOCK_NAME,))
        if not (cursor.fetchone() or {}).get("got"):
            raise RuntimeError("Timed out waiting for the schema migration lock.")
        try:
            _ensure_ledger(cursor)
            for version, module in _MIGRATIONS:
                if _applied(cursor, version):
                    continue
                log.warning("Applying schema migration %s ...", version)
                module.apply(cursor)
                cursor.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
                )
                conn.commit()
                log.warning("Schema migration %s applied.", version)
        finally:
            cursor.execute("SELECT RELEASE_LOCK(%s)", (_LOCK_NAME,))
            cursor.fetchall()
    finally:
        cursor.close()
        conn.close()
