"""Runs the SQL migration files in ``database/`` on startup.

Every migration is a plain ``.sql`` file (``database/migration_NNN_*.sql``)
that can also be imported by hand in phpMyAdmin / the mysql client.
``run_pending_migrations()`` is called once from ``create_app()``: each file
listed in ``_MIGRATIONS`` that is not yet in ``schema_migrations`` is
executed statement by statement, then recorded. The files are idempotent,
so a file that was already imported by hand is harmless to run again, and a
restart is a single cheap lookup.

``DELIMITER`` lines (used for stored procedures) are honoured the same way
the mysql client honours them.
"""

import logging
import os

from database.connection import get_db

log = logging.getLogger(__name__)

_SQL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Ordered list of (version, file in database/). Append new migrations at the
# end. The version must match what the file records in schema_migrations.
_MIGRATIONS = [
    ("015_identity_tables", "migration_015_identity_tables.sql"),
    ("017_cell_change_history", "migration_017_cell_change_history.sql"),
    ("018_production_packages", "migration_018_production_packages.sql"),
    ("019_client_cost_internal_status", "migration_019_client_cost_internal_status.sql"),
    ("020_project_shot_assignments", "migration_020_project_shot_assignments.sql"),
]

# Serialises concurrent starts (Flask's debug reloader runs two processes).
_LOCK_NAME = "vfxpick_schema_migrations"


def split_sql(text):
    """Split a SQL script into statements, like the mysql client does.

    Handles ``DELIMITER`` lines, quoted strings / identifiers and ``--``,
    ``#`` and ``/* */`` comments (a delimiter inside them doesn't end a
    statement). Comments are dropped; empty statements are skipped.
    """
    statements = []
    delimiter = ";"
    buf = []
    i = 0
    n = len(text)
    at_line_start = True
    while i < n:
        if at_line_start:
            # DELIMITER is a client directive on its own line.
            j = i
            while j < n and text[j] in " \t":
                j += 1
            if text[j:j + 10].upper() == "DELIMITER " and not "".join(buf).strip():
                end = text.find("\n", j)
                end = n if end < 0 else end
                delimiter = text[j + 10:end].strip()
                i = end + 1
                continue
            at_line_start = False
        ch = text[i]
        if ch == "\n":
            at_line_start = True
            buf.append(ch)
            i += 1
        elif ch in ("'", '"', "`"):
            j = i + 1
            while j < n:
                if text[j] == "\\" and ch != "`":
                    j += 2
                    continue
                if text[j] == ch:
                    if j + 1 < n and text[j + 1] == ch:  # doubled quote
                        j += 2
                        continue
                    break
                j += 1
            buf.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("--", i) and (i + 2 >= n or text[i + 2] in " \t\r\n") or ch == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif text.startswith(delimiter, i):
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += len(delimiter)
        else:
            buf.append(ch)
            i += 1
    stmt = "".join(buf).strip()
    if stmt:
        statements.append(stmt)
    return statements


def _run_file(cursor, filename):
    with open(os.path.join(_SQL_DIR, filename), encoding="utf-8") as f:
        statements = split_sql(f.read())
    for statement in statements:
        cursor.execute(statement)
        if cursor.with_rows:
            cursor.fetchall()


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
            for version, filename in _MIGRATIONS:
                if _applied(cursor, version):
                    continue
                log.warning("Applying schema migration %s (%s) ...", version, filename)
                _run_file(cursor, filename)
                cursor.execute(
                    "INSERT IGNORE INTO schema_migrations (version) VALUES (%s)",
                    (version,),
                )
                conn.commit()
                log.warning("Schema migration %s applied.", version)
        finally:
            cursor.execute("SELECT RELEASE_LOCK(%s)", (_LOCK_NAME,))
            cursor.fetchall()
    finally:
        cursor.close()
        conn.close()
