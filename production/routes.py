"""Production routes.

Production department concerns/issues tracker with editable cells.
Tracks concerns distinct from the actual shot data.
Includes role-based access control.
"""

import logging
from datetime import date, datetime, timedelta

from flask import Blueprint, request

from auth.middleware import token_required
from access.routes import (
    delete_enabled_for_user,
    import_enabled_for_user,
    menu_granted_for_user,
)
from common.constants import BROAD_ACCESS_ROLES
from collab.presence import hub, safe_broadcast_row, safe_broadcast_rows_changed
from common.audit import write_activity_log
from common.cache_instance import cache
from common.cell_history import (
    GRID_PRODUCTION,
    GRID_PROJECTS,
    diff_values,
    new_batch_id,
    record_cell_changes,
)
from common.db_utils import (
    generate_prefixed_id,
    get_user,
    run_query,
    to_iso,
    to_sql_date,
)
from common.http import failure, success
from common.options_store import (
    CURRENCY_CATEGORY,
    canonical_currency,
    list_currencies,
    upsert_option,
)
from database.connection import get_db
from production import grid_filters
from production import packages as pkg

production_bp = Blueprint("production", __name__)

log = logging.getLogger(__name__)

# ─── Production Management Grid (Excel template columns) ───────────────────
# Maps the 20 Excel-template columns, plus Client Approved Cost and Currency,
# to production_grid table columns.
# The grid lives in its own dedicated table (production_grid) so it never
# mixes with the Projects module's `shots` data.
GRID_FIELDS = {
    "coordinator": "coordinator",
    "month": "month",
    "shotsReceivedDate": "shots_received_date",
    "clientForRef": "client_for_ref",
    "client": "client_name",
    "show": "show_name",
    "wipEta": "wip_eta",
    "eta": "eta",
    "shotCode": "shot_code",
    "frames": "frames",
    "tasks": "tasks",
    "reviewNotes": "review_notes",
    "status": "status",
    "deliveredOn": "delivered_on",
    "workStation": "work_station",
    "shotMandays": "shot_mandays",
    "approvedClientMd": "approved_client_md",
    "flEta": "fl_eta",
    "flMandays": "fl_mandays",
    "clientApprovedCost": "client_approved_cost",
    "currency": "currency",
}


def _grid_to_json(row, sno=None):
    """Convert a production_grid row into the grid payload.

    ``sNo`` is the row's position inside its package (``s_no``), never its
    index in a page or a filtered result.
    """
    if not row:
        return None
    if sno is None:
        sno = row.get("s_no")
    package_id = row.get("package_id")
    return {
        "sNo": int(sno) if sno is not None else None,
        "shotId": row.get("grid_id"),
        "packageId": int(package_id) if package_id is not None else None,
        "packageName": row.get("package_name"),
        "packageReceivedDate": to_iso(row.get("package_received_date")),
        "packageRows": int(row["package_rows"]) if row.get("package_rows") is not None else None,
        "coordinator": row.get("coordinator"),
        "month": row.get("month"),
        "shotsReceivedDate": to_iso(row.get("shots_received_date")),
        "clientForRef": row.get("client_for_ref"),
        "client": row.get("client_name"),
        "show": row.get("show_name"),
        "wipEta": to_iso(row.get("wip_eta")),
        "eta": to_iso(row.get("eta")),
        "shotCode": row.get("shot_code"),
        "frames": row.get("frames"),
        "tasks": grid_filters.title_case_tasks(row.get("tasks")),
        "reviewNotes": row.get("review_notes"),
        "status": row.get("status"),
        "deliveredOn": to_iso(row.get("delivered_on")),
        "workStation": row.get("work_station"),
        "shotMandays": float(row["shot_mandays"]) if row.get("shot_mandays") is not None else 0.0,
        "approvedClientMd": float(row["approved_client_md"]) if row.get("approved_client_md") is not None else 0.0,
        "flEta": to_iso(row.get("fl_eta")),
        "flMandays": float(row["fl_mandays"]) if row.get("fl_mandays") is not None else 0.0,
        "clientApprovedCost": row.get("client_approved_cost"),
        "currency": row.get("currency"),
    }


# Newest package first, then S.No inside each package (see packages.py).
_GRID_SELECT = f"""
    SELECT g.grid_id, g.coordinator, g.month, g.shots_received_date,
           g.client_for_ref, g.client_name, g.show_name, g.wip_eta, g.eta,
           g.shot_code, g.frames, g.tasks, g.review_notes, g.status,
           g.delivered_on, g.work_station, g.shot_mandays,
           g.approved_client_md, g.fl_eta, g.fl_mandays,
           g.client_approved_cost, g.currency, g.created_at,
           g.package_id, g.s_no,
           p.package_name, p.received_date AS package_received_date,
           pc.n AS package_rows
    FROM production_grid g
    LEFT JOIN {pkg.PACKAGES_TABLE} p ON p.id = g.package_id
    LEFT JOIN (
        SELECT package_id, COUNT(*) AS n FROM production_grid GROUP BY package_id
    ) pc ON pc.package_id = g.package_id
    {pkg.GRID_ORDER_SQL}
"""

# Upper bound for one page, so a bad client can't ask for everything
# through the paged path (omit ``limit`` to get the full grid on purpose).
_GRID_MAX_PAGE = 1000


@production_bp.route("/grid", methods=["GET"])
@token_required
def get_production_grid(current_user_id):
    """Get the production management grid, optionally filtered and paged.

    Query params (all optional):
      limit   - rows per page (infinite scroll sends 15). Omitted = all rows.
      offset  - rows to skip in the filtered result.
      filters - JSON, see ``grid_filters.parse_filters``.

    Rows come newest package first, then by S.No inside the package.
    ``sNo`` is the row's stored position in its package, so a row keeps its
    S.No whatever filter or page is shown. Filtering runs in Python with the
    same rules the frontend used, so results are unchanged.
    """
    user = get_user(current_user_id)
    if not _accessible_roles(user):
        return failure("Access denied", 403)

    limit = request.args.get("limit", type=int)
    offset = max(request.args.get("offset", type=int, default=0), 0)
    if limit is not None:
        limit = min(max(limit, 1), _GRID_MAX_PAGE)

    try:
        filters = grid_filters.parse_filters(request.args.get("filters"))
    except (ValueError, TypeError) as e:
        return failure(f"Invalid filters: {e}", 400)

    try:
        rows = run_query(_GRID_SELECT, fetch_all=True) or []
        grid = [_grid_to_json(row) for row in rows]
        if grid_filters.has_active_filters(filters):
            grid = [r for r in grid if grid_filters.row_matches(r, filters)]

        total = len(grid)
        if limit is None:
            page = grid[offset:]
        else:
            page = grid[offset:offset + limit]

        return success({
            "rows": page,
            "total": total,
            "offset": offset,
            "limit": limit,
            "hasMore": offset + len(page) < total,
        })
    except Exception as e:
        return failure(f"Failed to fetch production grid: {e}", 500)


# Columns whose distinct values feed the filter dialog's chip lists.
_FILTER_OPTION_COLUMNS = {
    "coordinator": "coordinator",
    "month": "month",
    "status": "status",
    "workStation": "work_station",
    "tasks": "tasks",
}


@production_bp.route("/grid/filter-options", methods=["GET"])
@token_required
def get_production_grid_filter_options(current_user_id):
    """Distinct values for the filter dialog's chips.

    The grid only holds the rows scrolled so far, so the dialog can no longer
    build its option lists from them. Review notes come with a row count
    because the dialog ranks them by frequency.
    """
    user = get_user(current_user_id)
    if not _accessible_roles(user):
        return failure("Access denied", 403)

    try:
        values = {}
        for key, column in _FILTER_OPTION_COLUMNS.items():
            rows = run_query(
                f"SELECT DISTINCT TRIM({column}) AS v FROM production_grid "
                f"WHERE {column} IS NOT NULL AND TRIM({column}) <> ''",
                fetch_all=True,
            ) or []
            values[key] = [r["v"] for r in rows]
        # "ROTO" and "roto" are one option, spelled "Roto".
        values["tasks"] = list(
            dict.fromkeys(grid_filters.title_case_tasks(v) for v in values["tasks"])
        )

        values["currency"] = list_currencies()

        note_rows = run_query(
            "SELECT TRIM(review_notes) AS v, COUNT(*) AS n FROM production_grid "
            "WHERE review_notes IS NOT NULL AND TRIM(review_notes) <> '' "
            "GROUP BY TRIM(review_notes)",
            fetch_all=True,
        ) or []
        review_notes = [{"value": r["v"], "count": int(r["n"])} for r in note_rows]

        return success({"values": values, "reviewNotes": review_notes})
    except Exception as e:
        return failure(f"Failed to fetch filter options: {e}", 500)


@production_bp.route("/currencies", methods=["GET"])
@token_required
def get_currencies(current_user_id):
    """Currencies for the Currency dropdown (defaults + the ones users added)."""
    if not _accessible_roles(get_user(current_user_id)):
        return failure("Access denied", 403)
    try:
        return success({"currencies": list_currencies()})
    except Exception as e:
        return failure(f"Failed to fetch currencies: {e}", 500)


@production_bp.route("/currencies", methods=["POST"])
@token_required
def add_currency(current_user_id):
    """Add a currency to the shared list. Body: {"currency": "AED"}.

    Adding one that exists (any letter case) returns the existing entry.
    """
    if not _can_edit_concern(get_user(current_user_id)):
        return failure("Access denied", 403)
    data = request.get_json(silent=True) or {}
    currency = " ".join(str(data.get("currency") or "").split())
    if not currency:
        return failure("currency is required.", 400)
    if len(currency) > 50:
        return failure("Currency must be 50 characters or fewer.", 400)
    if not any(ch.isalpha() for ch in currency):
        return failure("Currency must contain at least one letter.", 400)
    if currency.lower() == "blank":
        return failure("'Blank' is reserved for rows without a currency.", 400)
    try:
        existing = canonical_currency(currency, list_currencies())
        if existing is None:
            upsert_option(CURRENCY_CATEGORY, currency)
            write_activity_log(
                current_user_id,
                "Production Management",
                "CREATE",
                "Currency",
                currency,
                {},
            )
        # /auth/options carries the list too.
        cache.delete("app_options")
        return success(
            {
                "currency": existing or currency,
                "currencies": list_currencies(),
                "created": existing is None,
            },
            200 if existing else 201,
        )
    except Exception as e:
        return failure(f"Failed to add currency: {e}", 500)


@production_bp.route("/pickouts", methods=["GET"])
@token_required
def production_grid_pickouts(current_user_id):
    """Production-grid rows whose ETA falls today or tomorrow (Home pickouts).

    The Home page's "Production Pickouts" list is sourced from the imported
    Jan-Dec working file (production_grid), exactly like the Project Pickouts
    list is sourced from the shots table. Only rows whose ETA month/day
    equals today or tomorrow are returned (the stored year of imported Excel
    dates is meaningless and ignored), ordered by ETA then show/shot.
    """
    user = get_user(current_user_id)
    if not _accessible_roles(user):
        return failure("Access denied", 403)

    today_md = date.today().strftime("%m-%d")
    tomorrow_md = (date.today() + timedelta(days=1)).strftime("%m-%d")

    try:
        rows = run_query(
            """
            SELECT grid_id, coordinator, month, shots_received_date,
                   client_for_ref, client_name, show_name, wip_eta, eta,
                   shot_code, frames, tasks, review_notes, status,
                   delivered_on, work_station, shot_mandays,
                   approved_client_md, fl_eta, fl_mandays,
                   client_approved_cost, currency, created_at,
                   package_id, s_no
            FROM production_grid
            WHERE DATE_FORMAT(eta, '%m-%d') IN (%s, %s)
            ORDER BY DATE_FORMAT(eta, '%m-%d') ASC, show_name ASC,
                     shot_code ASC
            """,
            (today_md, tomorrow_md),
            fetch_all=True,
        )
        pickouts = [_grid_to_json(row) for row in rows]
        return success({"pickouts": pickouts, "total": len(pickouts)})
    except Exception as e:
        return failure(f"Failed to fetch production pickouts: {e}", 500)


_GRID_INT_FIELDS = {"frames"}
_GRID_DECIMAL_FIELDS = {"shotMandays", "approvedClientMd", "flMandays"}


def _validate_grid_value(client_key, db_column, value, currencies=None):
    """Validate one edited cell. Returns (ok, sql_value, error_message).

    Client Approved Cost is free text. Currency must be one of ``currencies``
    (matched case-insensitively and stored the way the list spells it).

    Frames must be a whole number, man-days a non-negative decimal and date
    columns a recognisable date. Blank always clears the cell (NULL). Before
    this check an invalid date was silently stored as NULL, wiping the cell.
    """
    if value is None or (isinstance(value, str) and value.strip() in ("", "-", "—")):
        if client_key == "shotCode":
            return False, None, "Shot ID cannot be empty"
        return True, None, None
    if db_column in _DATE_COLUMNS:
        iso = to_sql_date(value)
        if iso is None:
            return False, None, f"'{value}' is not a valid date"
        return True, iso, None
    if client_key in _GRID_INT_FIELDS or client_key in _GRID_DECIMAL_FIELDS:
        text = str(value).strip().replace(",", "")
        try:
            number = float(text)
        except ValueError:
            kind = "a whole number" if client_key in _GRID_INT_FIELDS else "a number"
            return False, None, f"'{value}' is not {kind}"
        if number != number or number in (float("inf"), float("-inf")):
            return False, None, f"'{value}' is not a number"
        if number < 0:
            return False, None, "must be zero or more"
        if client_key in _GRID_INT_FIELDS:
            if number != int(number):
                return False, None, f"'{value}' is not a whole number"
            return True, int(number), None
        return True, round(number, 2), None
    if client_key == "currency":
        known = canonical_currency(
            value, list_currencies() if currencies is None else currencies
        )
        if known is None:
            return False, None, f"'{value}' is not in the currency list. Add it first."
        return True, known, None
    if client_key == "tasks":
        return True, grid_filters.title_case_tasks(value), None
    return True, str(value).strip(), None


@production_bp.route("/grid/sync", methods=["POST"])
@token_required
def sync_production_grid(current_user_id):
    """Bulk-update edited grid cells on the production_grid table.

    Body: {"rows": [{"shotId": "...", "updates": {"coordinator": "...", ...}}],
           "source": "paste" | "fill" | "edit" | ... (optional, for history),
           "batchId": "..." (optional)}
    Only keys present in GRID_FIELDS are applied. Each cell is validated on
    its own: an invalid cell is reported in ``cellErrors`` and skipped while
    the row's other cells are still saved. A cell another user is editing
    right now (live presence lock) is refused the same way. Every saved cell
    is written to the cell change history, and other open grids receive the
    updated row over the presence socket.
    """
    user = get_user(current_user_id)
    if not _can_edit_concern(user):
        return failure("Access denied", 403)

    data = request.get_json() or {}
    rows = data.get("rows", [])
    if not rows:
        return failure("rows are required", 400)
    source = data.get("source")
    batch_id = data.get("batchId") or new_batch_id()

    updated_count = 0
    errors = []
    cell_errors = []
    regroup = []  # rows whose Client / Show changed
    # Read the currency list once per request, and only when it is needed.
    currencies = (
        list_currencies()
        if any(
            isinstance(entry, dict) and "currency" in (entry.get("updates") or {})
            for entry in rows
        )
        else []
    )

    for idx, entry in enumerate(rows):
        try:
            grid_id = entry.get("shotId")
            updates = entry.get("updates", {})
            if not grid_id or not updates:
                errors.append({"row": idx, "error": "shotId and updates are required"})
                continue

            old_row = run_query(
                "SELECT * FROM production_grid WHERE grid_id = %s",
                (grid_id,),
                fetch_one=True,
            )
            if not old_row:
                errors.append({"row": idx, "shotId": grid_id, "error": "Row not found"})
                continue

            sets = []
            params = []
            saved_fields = []
            for client_key, db_column in GRID_FIELDS.items():
                if client_key not in updates:
                    continue
                editor = hub.blocked_by_other(
                    GRID_PRODUCTION, grid_id, client_key, current_user_id
                )
                if editor:
                    cell_errors.append(
                        {
                            "shotId": grid_id,
                            "field": client_key,
                            "error": f"{editor} is editing this cell",
                        }
                    )
                    continue
                ok, value, message = _validate_grid_value(
                    client_key, db_column, updates[client_key], currencies
                )
                if not ok:
                    cell_errors.append(
                        {"shotId": grid_id, "field": client_key, "error": message}
                    )
                    continue
                sets.append(f"{db_column} = %s")
                params.append(value)
                saved_fields.append(client_key)

            if not sets:
                if not any(e["shotId"] == grid_id for e in cell_errors):
                    errors.append({"row": idx, "error": "no editable fields supplied"})
                continue

            sets.append("updated_at = CURRENT_TIMESTAMP")
            params.append(grid_id)

            run_query(
                f"UPDATE production_grid SET {', '.join(sets)} WHERE grid_id = %s",
                params,
            )
            new_row = run_query(
                "SELECT * FROM production_grid WHERE grid_id = %s",
                (grid_id,),
                fetch_one=True,
            )
            old_json = _grid_to_json(old_row) or {}
            new_json = _grid_to_json(new_row) or {}
            if "shotsReceivedDate" in saved_fields and new_row.get("package_id"):
                _refresh_package_received_date(new_row["package_id"])
            if "client" in saved_fields or "show" in saved_fields:
                regroup.append(grid_id)
            record_cell_changes(
                GRID_PRODUCTION,
                grid_id,
                diff_values(old_json, new_json, saved_fields),
                user,
                batch_id=batch_id,
                source=source,
            )
            write_activity_log(
                current_user_id,
                "Production Management",
                "UPDATE",
                "Production Grid",
                grid_id,
                {"fields": saved_fields, "values": {k: updates[k] for k in saved_fields}},
            )
            safe_broadcast_row(GRID_PRODUCTION, grid_id, new_json, user)
            updated_count += 1
        except Exception as e:
            errors.append({"row": idx, "error": str(e)})

    moved = _regroup(regroup)
    if moved:
        safe_broadcast_rows_changed(GRID_PRODUCTION, user)
    if updated_count:
        _projects_changed()

    return success(
        {
            "updated": updated_count,
            # Rows that now sit in another package: the grid reloads.
            "regrouped": moved,
            "errors": errors,
            "cellErrors": cell_errors,
            "total": len(rows),
            "batchId": batch_id,
        }
    )


# ─── Grid import / manual creation helpers ────────────────────────────────────

# Columns persisted for the production management grid (in INSERT/UPDATE order).
GRID_INSERT_COLUMNS = [
    "coordinator",
    "month",
    "shots_received_date",
    "client_for_ref",
    "wip_eta",
    "eta",
    "frames",
    "tasks",
    "review_notes",
    "status",
    "delivered_on",
    "work_station",
    "shot_mandays",
    "approved_client_md",
    "fl_eta",
    "fl_mandays",
    "client_approved_cost",
    "currency",
]

# Columns added after the first API version -> their JSON key. A client that
# does not send the key must not blank the stored value.
_OPTIONAL_GRID_COLUMNS = {
    "client_approved_cost": "clientApprovedCost",
    "currency": "currency",
}

# Grid JSON key -> DB column (a superset of GRID_FIELDS including shotCode).
# Note: GRID_FIELDS (above) is the live mapping used by /grid/sync; this map
# is retained for reference/import tooling.
_DATE_COLUMNS = {
    "shots_received_date",
    "wip_eta",
    "eta",
    "delivered_on",
    "fl_eta",
}


def _grid_null(value):
    """Normalise empty/placeholder strings to None (mirrors the sync flow)."""
    if value is None:
        return None
    text = str(value).strip()
    if text in ("", "-", "--", "n/a", "na", "null", "none", "None"):
        return None
    return text


def _grid_int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _grid_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _grid_status(value):
    """The Status cell exactly as the spreadsheet spells it.

    Import is a faithful copy of the file, so the value is never mapped onto a
    fixed list and never replaced with a default: ``HOLD``, ``Hold as of now``
    and ``Delivererd`` are all stored as written. A blank cell becomes NULL.
    """
    return _grid_null(value)


# ─── Import row identity: source_row_ref ─────────────────────────────────────
# An imported row is identified by
#   (client, show, tasks, shot_code, review_notes, source_row_ref)
# where source_row_ref is the line's row number inside the imported file.
# The old key stopped at review_notes, which is NOT unique in real
# spreadsheets: the same shot + department + notes legitimately appears on
# many lines (one per element/submission), each with its own Frames, ETA,
# Shot man-days and Status. Those lines used to be merged into one row.
# See database/migration_012_production_grid_source_row_ref.sql for the
# measured numbers. Hand-created rows keep source_row_ref NULL and behave
# exactly as before.
_GRID_SOURCE_REF_READY = False


def _ensure_grid_source_row_ref(cursor):
    """Add production_grid.source_row_ref on demand (idempotent).

    Mirrors the create-on-demand convention used elsewhere in the backend so
    a database that has not run migration_012 by hand still works. Runs at
    most once per process.
    """
    global _GRID_SOURCE_REF_READY
    if _GRID_SOURCE_REF_READY:
        return
    cursor.execute(
        "SELECT COUNT(*) AS n FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'production_grid' "
        "AND COLUMN_NAME = 'source_row_ref'"
    )
    row = cursor.fetchone()
    if not row or int(row.get("n") or 0) == 0:
        cursor.execute(
            "ALTER TABLE production_grid "
            "ADD COLUMN source_row_ref VARCHAR(80) DEFAULT NULL AFTER review_notes"
        )
        try:
            cursor.execute(
                "ALTER TABLE production_grid "
                "ADD INDEX idx_production_grid_source_ref (source_row_ref)"
            )
        except Exception:
            # The index is an optimisation only - never fail an import for it.
            pass
    _GRID_SOURCE_REF_READY = True


def _next_prefixed_id(cursor, table, id_column, prefix, id_state, key):
    """Generate sequential prefixed IDs within one request/transaction.

    The next number is MAX(numeric suffix)+1 (not COUNT), so gaps or deletions
    never cause collisions, and it runs on the SAME transaction cursor so
    auto-created rows in flight are visible and IDs never collide within a
    batch.
    """
    if id_state.get(key) is None:
        cursor.execute(
            f"SELECT COALESCE(MAX(CAST(SUBSTRING({id_column}, %s) AS UNSIGNED)), 0) "
            f"AS max_id FROM {table}",
            (len(prefix) + 1,),
        )
        row = cursor.fetchone()
        id_state[key] = int(row["max_id"] or 0) + 1
    seq = id_state[key]
    id_state[key] = seq + 1
    return f"{prefix}{seq}"


def _grid_currency(value, currencies):
    """Currency for a created/imported row: the list's spelling when it is a
    known currency, otherwise exactly as written (import copies the file)."""
    text = _grid_null(value)
    if text is None:
        return None
    return canonical_currency(text, currencies) or text


def _grid_db_params(row, status, currencies):
    """Convert a grid JSON row into the flat param tuple for INSERT/UPDATE
    (same order as GRID_INSERT_COLUMNS)."""
    return (
        row.get("coordinator"),
        row.get("month"),
        to_sql_date(row.get("shotsReceivedDate")),
        row.get("clientForRef"),
        to_sql_date(row.get("wipEta")),
        to_sql_date(row.get("eta")),
        _grid_int(row.get("frames")),
        grid_filters.title_case_tasks(row.get("tasks")),
        row.get("reviewNotes"),
        status,
        to_sql_date(row.get("deliveredOn")),
        row.get("workStation"),
        _grid_float(row.get("shotMandays")),
        _grid_float(row.get("approvedClientMd")),
        to_sql_date(row.get("flEta")),
        _grid_float(row.get("flMandays")),
        _grid_null(row.get("clientApprovedCost")),
        _grid_currency(row.get("currency"), currencies),
    )


def _refresh_package_received_date(package_id):
    """Keep a package's received date (its sort key) in step with its rows."""
    conn = get_db()
    try:
        cursor = conn.cursor(dictionary=True, buffered=True)
        pkg.refresh_received_date(cursor, package_id)
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        conn.close()


def _regroup(grid_ids):
    """Put rows whose Client / Show changed into the package that matches."""
    if not grid_ids:
        return []
    conn = get_db()
    try:
        cursor = conn.cursor(dictionary=True, buffered=True)
        conn.start_transaction()
        moved = pkg.regroup_rows(cursor, grid_ids)
        conn.commit()
        return moved
    except Exception:
        # The edit itself is saved; the next change to the row retries this.
        conn.rollback()
        log.exception("Could not regroup production rows %s", grid_ids)
        return []
    finally:
        conn.close()


def _projects_changed():
    """Open Projects grids show live Production rows: have them reload. No
    user is named, so the editor's own Projects tab refreshes too."""
    safe_broadcast_rows_changed(GRID_PROJECTS)


def _fits_package(cursor, package_id, client_name, show_name):
    """Can a new row with this Client + Show join the package? A row typed
    with another Show goes to that Show's own package instead."""
    if package_id is None:
        return False
    cursor.execute(
        f"SELECT client_name, package_name FROM {pkg.PACKAGES_TABLE} WHERE id = %s",
        (package_id,),
    )
    package = cursor.fetchone()
    return bool(package) and pkg.belongs_to(client_name, show_name, package)


_PLACEMENTS = {"above", "below", "end"}


@production_bp.route("/grid", methods=["POST"])
@token_required
def create_production_grid_row(current_user_id):
    """Create a production-grid row, optionally at a position in a package.

    Body: {"client": "...", "show": "...", "shotCode": "...",
           "tasks": "ROTO", ...grid fields...,
           "packageId": 12,              (optional) package to add to
           "anchorId": "GRID40",         (optional) row to insert next to
           "placement": "above" | "below" | "end"}

    Where the row goes:

    * ``anchorId`` + ``above``/``below``: into the anchor's package, taking
      the anchor's S.No (above) or the next one (below). Every later row in
      that package moves down by one; other packages are untouched. If the
      anchor was deleted meanwhile the row is appended to ``packageId``.
    * ``packageId`` (or ``placement: end``): appended to that package.
    * Neither, or the row's Client / Show name another package: appended to
      the package matching Client + Show, which is created when there is none.

    The response carries the new row's ``shotId`` (its permanent id),
    ``packageId``, ``sNo`` and ``renumbered`` (``[{id, sNo}]`` of rows that
    moved). The package is locked for the transaction, so concurrent inserts
    never share an S.No, and saves keyed by ``shotId`` are never affected.

    Legacy behaviour is kept for a create with no package or anchor: if a
    HAND-CREATED row with the same (client, show, tasks, shot_code,
    review_notes) already exists it is UPDATED instead of duplicated.
    Imported rows (``source_row_ref`` set) are never matched.
    """
    user = get_user(current_user_id)
    if not _can_edit_concern(user):
        return failure("Access denied", 403)
    if not import_enabled_for_user(user):
        return failure("Access denied: import is disabled for your department", 403)

    data = request.get_json(silent=True) or {}
    client_name = _grid_null(data.get("client")) or ""
    show_name = _grid_null(data.get("show")) or ""
    shot_code = _grid_null(data.get("shotCode"))
    tasks = _grid_null(data.get("tasks")) or _grid_null(data.get("department"))
    if not shot_code or not tasks:
        return failure("shotCode and tasks (department) are required", 400)

    anchor_id = _grid_null(data.get("anchorId"))
    placement = (_grid_null(data.get("placement")) or "").lower()
    if placement and placement not in _PLACEMENTS:
        return failure("placement must be above, below or end", 400)
    try:
        requested_package = (
            int(data["packageId"]) if data.get("packageId") not in (None, "") else None
        )
    except (TypeError, ValueError):
        return failure("packageId must be a number", 400)
    positioned = bool(anchor_id or requested_package)

    status = _grid_status(data.get("status"))
    currencies = list_currencies()
    currency = _grid_null(data.get("currency"))
    if currency and canonical_currency(currency, currencies) is None:
        return failure(f"'{currency}' is not in the currency list. Add it first.", 400)
    params = _grid_db_params(data, status, currencies)
    review_notes = _grid_null(data.get("reviewNotes")) or ""

    conn = get_db()
    try:
        cursor = conn.cursor(dictionary=True, buffered=True)

        # The lookup below filters on source_row_ref, so make sure the column
        # exists even on a database that predates migration_012. DDL commits
        # implicitly, so it runs before the transaction starts.
        _ensure_grid_source_row_ref(cursor)
        conn.start_transaction()

        if not positioned:
            # Idempotency is scoped to hand-created rows only (source_row_ref
            # IS NULL), so adding a row by hand never overwrites an import.
            cursor.execute(
                "SELECT grid_id FROM production_grid "
                "WHERE client_name = %s AND show_name = %s AND tasks = %s "
                "AND shot_code = %s AND COALESCE(review_notes, '') = COALESCE(%s, '') "
                "AND source_row_ref IS NULL",
                (client_name, show_name, tasks, shot_code, review_notes),
            )
            existing = cursor.fetchone()
            if existing:
                updates = [
                    (col, value)
                    for col, value in zip(GRID_INSERT_COLUMNS, params)
                    if col not in _OPTIONAL_GRID_COLUMNS
                    or _OPTIONAL_GRID_COLUMNS[col] in data
                ]
                update_sql = f"""
                    UPDATE production_grid
                    SET {', '.join([f'{col} = %s' for col, _ in updates])},
                        updated_at = CURRENT_TIMESTAMP
                    WHERE grid_id = %s
                """
                cursor.execute(
                    update_sql, (*[v for _, v in updates], existing["grid_id"])
                )
                conn.commit()
                write_activity_log(
                    current_user_id,
                    "Production Management",
                    "UPDATE",
                    "Production Grid",
                    existing["grid_id"],
                    {"source": "manual create", "status": status},
                )
                safe_broadcast_rows_changed(GRID_PRODUCTION, user)
                _projects_changed()
                return success(
                    {
                        "shotId": existing["grid_id"],
                        "message": "Row already exists — updated with incoming data.",
                    },
                    200,
                )

        # ── Which package, which S.No ──────────────────────────────────────
        package_id = None
        s_no = None
        renumbered = []
        if anchor_id and placement in ("above", "below"):
            cursor.execute(
                "SELECT package_id FROM production_grid WHERE grid_id = %s",
                (anchor_id,),
            )
            anchor = cursor.fetchone()
            if anchor and _fits_package(
                cursor, anchor.get("package_id"), client_name, show_name
            ):
                package_id = int(anchor["package_id"])
                pkg.lock_package(cursor, package_id)
                # Re-read under the lock with a *locking* read: a plain read
                # would come from the snapshot taken before the lock and miss
                # another coordinator's just-committed shift.
                cursor.execute(
                    "SELECT s_no FROM production_grid WHERE grid_id = %s FOR UPDATE",
                    (anchor_id,),
                )
                anchor = cursor.fetchone()
                if anchor and anchor.get("s_no") is not None:
                    s_no = int(anchor["s_no"]) + (1 if placement == "below" else 0)
                    renumbered = pkg.open_gap(cursor, package_id, s_no)
        if package_id is None and _fits_package(
            cursor, requested_package, client_name, show_name
        ):
            if pkg.lock_package(cursor, requested_package):
                package_id = requested_package
        if package_id is None:
            package_id, _ = pkg.find_or_create_package(
                cursor,
                client_name,
                show_name,
                received_date=to_sql_date(data.get("shotsReceivedDate")),
                coordinator=_grid_null(data.get("coordinator")),
                month=_grid_null(data.get("month")),
                client_for_ref=_grid_null(data.get("clientForRef")),
            )
            pkg.lock_package(cursor, package_id)
        if s_no is None:
            s_no = pkg.next_s_no(cursor, package_id)

        grid_id = _next_prefixed_id(
            cursor, "production_grid", "grid_id", "GRID", {}, "grid"
        )
        insert_sql = f"""
            INSERT INTO production_grid
                (grid_id, client_name, show_name, shot_code, package_id, s_no,
                 {", ".join(GRID_INSERT_COLUMNS)})
            VALUES (%s, %s, %s, %s, %s, %s,
                    {", ".join(["%s"] * len(GRID_INSERT_COLUMNS))})
        """
        cursor.execute(
            insert_sql,
            (grid_id, client_name, show_name, shot_code, package_id, s_no, *params),
        )
        pkg.refresh_received_date(cursor, package_id)
        conn.commit()
        write_activity_log(
            current_user_id,
            "Production Management",
            "CREATE",
            "Production Grid",
            grid_id,
            {
                "source": "manual create",
                "status": status,
                "packageId": package_id,
                "sNo": s_no,
                "anchorId": anchor_id,
                "placement": placement or "end",
            },
        )
        safe_broadcast_rows_changed(GRID_PRODUCTION, user)
        _projects_changed()
        return success(
            {
                "shotId": grid_id,
                "packageId": package_id,
                "sNo": s_no,
                "renumbered": renumbered,
                "message": "Row created successfully",
            },
            201,
        )
    except Exception as e:
        conn.rollback()
        return failure(f"Failed to create grid row: {e}", 500)
    finally:
        conn.close()


@production_bp.route("/grid/packages", methods=["GET"])
@token_required
def list_production_packages(current_user_id):
    """Packages in grid order (newest first) with their row counts.

    Feeds "+ New row" (pick a package; its Client, Client for Ref, Show,
    Month, Shots Received Date and Co-ordinator are filled in).
    """
    user = get_user(current_user_id)
    if not _accessible_roles(user):
        return failure("Access denied", 403)
    try:
        rows = run_query(
            f"""
            SELECT p.id, p.client_name, p.package_name, p.received_date,
                   p.coordinator, p.month, p.client_for_ref,
                   COUNT(g.grid_id) AS row_count
            FROM {pkg.PACKAGES_TABLE} p
            LEFT JOIN production_grid g ON g.package_id = p.id
            GROUP BY p.id, p.client_name, p.package_name, p.received_date,
                     p.coordinator, p.month, p.client_for_ref
            HAVING COUNT(g.grid_id) > 0
            ORDER BY p.received_date DESC, p.id DESC
            """,
            fetch_all=True,
        ) or []
        return success({"packages": [pkg.package_to_json(r) for r in rows]})
    except Exception as e:
        return failure(f"Failed to fetch packages: {e}", 500)


@production_bp.route("/grid/bulk-upsert", methods=["POST"])
@token_required
def bulk_upsert_production_grid(current_user_id):
    """Append production-grid rows from an Excel/CSV file.

    Body: {"rows": [ {grid fields + client/show names + sourceRowRef}, ... ]}
    Client/show are stored as plain names in production_grid — no dependency
    on the shared clients/shows tables.

    Every accepted import row is inserted as a new record. ``source_row_ref``
    records the physical line of the imported file for traceability only; it
    does not identify a row. Re-importing a file therefore appends its rows.

    Nothing about the cell contents is validated, mapped or defaulted: the
    spreadsheet is the source of truth and every column — ``tasks`` included —
    is written exactly as the file spells it. Rows are never rejected for a
    missing shotCode, department, client or show.
    """
    user = get_user(current_user_id)
    if not _can_edit_concern(user):
        return failure("Access denied", 403)
    if not import_enabled_for_user(user):
        return failure("Access denied: import is disabled for your department", 403)

    data = request.get_json(silent=True) or {}
    rows = data.get("rows") or []
    if not isinstance(rows, list) or not rows:
        return failure("rows is required and must be a non-empty array.", 400)

    # ── Prepare every row without identity validation ──────────────────────
    # Do not use shotCode, client, show, or tasks as an import gate. Real
    # spreadsheets contain partial rows, and each physical non-empty row must
    # still be represented in the database.
    valid_rows = []
    errors = []
    for idx, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            errors.append(f"Row {idx}: invalid row format.")
            continue
        shot_code = _grid_null(row.get("shotCode"))
        tasks = _grid_null(row.get("tasks")) or _grid_null(row.get("department"))
        source_ref = _grid_null(row.get("sourceRowRef")) or ""
        valid_rows.append((idx, row, shot_code, tasks, source_ref))

    if not valid_rows:
        return success({"created": 0, "updated": 0, "errors": errors, "notes": []})

    currencies = list_currencies()
    conn = get_db()
    created = 0
    notes = []
    try:
        cursor = conn.cursor(dictionary=True, buffered=True)
        id_state = {}

        # Add production_grid.source_row_ref if this database predates
        # migration_012. Runs before any write, so the implicit commit MySQL
        # performs for DDL cannot disturb the import transaction.
        _ensure_grid_source_row_ref(cursor)

        insert_sql = f"""
            INSERT INTO production_grid
                (grid_id, client_name, show_name, shot_code, source_row_ref,
                 package_id, s_no, {", ".join(GRID_INSERT_COLUMNS)})
            VALUES (%s, %s, %s, %s, %s, %s, %s,
                    {", ".join(["%s"] * len(GRID_INSERT_COLUMNS))})
        """
        # Each line joins the package of its Client + Show (created on first
        # sight) and is appended after that package's last S.No, so the
        # file's order becomes the package's 1..N order.
        package_ids = {}
        next_sno = {}
        touched_packages = set()
        conn.start_transaction()
        for idx, row, shot_code, tasks, source_ref in valid_rows:
            client_name = _grid_null(row.get("client")) or ""
            show_name = _grid_null(row.get("show")) or ""
            try:
                status = _grid_status(row.get("status"))
                row_for_insert = dict(row)
                row_for_insert["tasks"] = tasks
                params = _grid_db_params(row_for_insert, status, currencies)
                key = pkg.package_key(client_name, show_name)
                package_id = package_ids.get(key)
                if package_id is None:
                    package_id, _ = pkg.find_or_create_package(
                        cursor,
                        client_name,
                        show_name,
                        received_date=to_sql_date(row.get("shotsReceivedDate")),
                        coordinator=_grid_null(row.get("coordinator")),
                        month=_grid_null(row.get("month")),
                        client_for_ref=_grid_null(row.get("clientForRef")),
                    )
                    pkg.lock_package(cursor, package_id)
                    package_ids[key] = package_id
                    next_sno[package_id] = pkg.next_s_no(cursor, package_id)
                s_no = next_sno[package_id]
                grid_id = _next_prefixed_id(
                    cursor,
                    "production_grid",
                    "grid_id",
                    "GRID",
                    id_state,
                    "grid",
                )
                cursor.execute(
                    insert_sql,
                    (
                        grid_id,
                        client_name,
                        show_name,
                        shot_code,
                        source_ref or None,
                        package_id,
                        s_no,
                        *params,
                    ),
                )
                next_sno[package_id] = s_no + 1
                touched_packages.add(package_id)
                write_activity_log(
                    current_user_id,
                    "Production Management",
                    "CREATE",
                    "Production Grid",
                    grid_id,
                    {"source": "bulk import", "status": status},
                )
                created += 1
            except Exception as e:
                errors.append(f"Row {idx}: {e}")

        for package_id in touched_packages:
            pkg.refresh_received_date(cursor, package_id)
        conn.commit()
    except Exception as e:
        conn.rollback()
        return failure(f"Failed to import grid rows: {e}", 500)
    finally:
        conn.close()

    if created:
        safe_broadcast_rows_changed(GRID_PRODUCTION, get_user(current_user_id))
        _projects_changed()
    return success(
        {
            "created": created,
            "updated": 0,
            "errors": errors,
            "notes": notes,
            "total": len(rows),
        }
    )


@production_bp.route("/grid/<grid_id>", methods=["DELETE"])
@token_required
def delete_production_grid_row(current_user_id, grid_id):
    """Delete a single production-grid row by its grid_id. Allowed for
    users who can access the grid AND whose department has delete enabled
    (per-department switch from the Access Provider page)."""
    user = get_user(current_user_id)
    if not delete_enabled_for_user(user):
        return failure(
            "Access denied: delete is disabled for your department", 403
        )

    conn = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True, buffered=True)
        conn.start_transaction()
        cursor.execute(
            "SELECT package_id FROM production_grid WHERE grid_id = %s", [grid_id]
        )
        found = cursor.fetchone()
        if not found:
            conn.rollback()
            return failure("Production grid row not found", 404)
        package_id = found.get("package_id")
        if package_id is not None:
            pkg.lock_package(cursor, package_id)
        cursor.execute("DELETE FROM production_grid WHERE grid_id = %s", [grid_id])
        renumbered = []
        if package_id is not None:
            # Close the gap: S.No stays 1..N inside the package.
            renumbered = pkg.renumber_package(cursor, package_id)
            pkg.delete_if_empty(cursor, package_id)
            pkg.refresh_received_date(cursor, package_id)
        conn.commit()
        write_activity_log(
            current_user_id,
            "Production Management",
            "DELETE",
            "Production Grid",
            grid_id,
        )
        safe_broadcast_rows_changed(GRID_PRODUCTION, user)
        _projects_changed()
        return success(
            {
                "message": "Grid row deleted successfully",
                "gridId": grid_id,
                "renumbered": renumbered,
            }
        )
    except Exception as e:
        if conn is not None:
            conn.rollback()
        return failure(f"Failed to delete grid row: {e}", 500)
    finally:
        if conn is not None:
            conn.close()


@production_bp.route("/grid/bulk-delete", methods=["POST"])
@token_required
def bulk_delete_production_grid(current_user_id):
    """Delete multiple production-grid rows in a single request.

    Body: {"gridIds": ["GRID1", "GRID2", ...]}
    Runs in one transaction; returns deleted/skipped counts. Skipped
    rows are grid_ids that do not exist in the table.
    """
    user = get_user(current_user_id)
    if not delete_enabled_for_user(user):
        return failure(
            "Access denied: delete is disabled for your department", 403
        )

    data = request.get_json(silent=True) or {}
    grid_ids = data.get("gridIds") or []
    if not isinstance(grid_ids, list) or not grid_ids:
        return failure("gridIds (list) is required.", 400)

    conn = get_db()
    deleted = 0
    skipped = 0
    try:
        cursor = conn.cursor(dictionary=True, buffered=True)
        conn.start_transaction()
        placeholders = ", ".join(["%s"] * len(grid_ids))
        cursor.execute(
            "SELECT DISTINCT package_id FROM production_grid "
            f"WHERE grid_id IN ({placeholders}) AND package_id IS NOT NULL",
            tuple(grid_ids),
        )
        package_ids = sorted(int(r["package_id"]) for r in cursor.fetchall() or [])
        for package_id in package_ids:
            pkg.lock_package(cursor, package_id)
        for grid_id in grid_ids:
            cursor.execute(
                "DELETE FROM production_grid WHERE grid_id = %s", (grid_id,)
            )
            if cursor.rowcount:
                deleted += 1
                write_activity_log(
                    current_user_id,
                    "Production Management",
                    "DELETE",
                    "Production Grid",
                    grid_id,
                    {"source": "bulk delete"},
                )
            else:
                skipped += 1
        # Close the gaps: every touched package goes back to 1..N.
        for package_id in package_ids:
            pkg.renumber_package(cursor, package_id)
            pkg.delete_if_empty(cursor, package_id)
            pkg.refresh_received_date(cursor, package_id)
        conn.commit()
    except Exception as e:
        conn.rollback()
        return failure(f"Failed to bulk delete grid rows: {e}", 500)
    finally:
        conn.close()

    if deleted:
        safe_broadcast_rows_changed(GRID_PRODUCTION, user)
        _projects_changed()
    return success(
        {
            "message": f"Deleted {deleted} row(s), skipped {skipped}.",
            "deleted": deleted,
            "skipped": skipped,
        }
    )


def _accessible_roles(user):
    """Return True if user can access production module."""
    if not user:
        return False
    if user["role"] in BROAD_ACCESS_ROLES or user["department"] == "Production":
        return True
    # Access Provider matrix: a user whose role AND department have the
    # production-management menu enabled can view production data too, so
    # "giving all permissions" actually opens the screens it grants.
    return menu_granted_for_user(user, "/production-management")


def _can_edit_concern(user):
    """Return True if user can edit production concerns."""
    if not user:
        return False
    if user["role"] in BROAD_ACCESS_ROLES or user["department"] == "Production":
        return True
    return menu_granted_for_user(user, "/production-management")


def _production_to_json(row):
    """Convert a production_data row to JSON."""
    if not row:
        return None
    return {
        "productionId": row["production_id"],
        "showId": row["show_id"],
        "shotId": row["shot_id"],
        "concernType": row["concern_type"],
        "concernDescription": row["concern_description"],
        "status": row["status"],
        "priority": row["priority"],
        "assignedTo": row["assigned_to"],
        "reportedBy": row["reported_by"],
        "reportedDate": row["reported_date"].isoformat() if row["reported_date"] else None,
        "dueDate": row["due_date"].isoformat() if row["due_date"] else None,
        "resolvedDate": row["resolved_date"].isoformat() if row["resolved_date"] else None,
        "plannedResolution": row["planned_resolution"],
        "actualResolution": row["actual_resolution"],
        "impactArea": row["impact_area"],
        "estimatedEffort": float(row["estimated_effort"]) if row["estimated_effort"] else 0,
        "actualEffort": float(row["actual_effort"]) if row["actual_effort"] else 0,
        "comments": row["comments"],
        "attachmentsUrl": row["attachments_url"],
        "department": row["department"],
        "createdAt": row["created_at"].isoformat() if row["created_at"] else None,
        "updatedAt": row["updated_at"].isoformat() if row["updated_at"] else None,
        "updatedBy": row["updated_by"],
    }


@production_bp.route("/concerns", methods=["GET"])
@token_required
def get_production_concerns(current_user_id):
    """Get production concerns (filtered by access level)."""
    user = get_user(current_user_id)
    if not _accessible_roles(user):
        return failure("Access denied", 403)

    show_id = request.args.get("showId", "")
    status_filter = request.args.get("status", "")
    priority_filter = request.args.get("priority", "")

    query = """
        SELECT production_id, show_id, shot_id, concern_type, concern_description, 
               status, priority, assigned_to, reported_by, reported_date, due_date, 
               resolved_date, planned_resolution, actual_resolution, impact_area, 
               estimated_effort, actual_effort, comments, attachments_url, department, 
               created_at, updated_at, updated_by
        FROM production_data
        WHERE 1 = 1
    """
    params = []

    if show_id:
        query += " AND show_id = %s"
        params.append(show_id)

    if status_filter:
        query += " AND status = %s"
        params.append(status_filter)

    if priority_filter:
        query += " AND priority = %s"
        params.append(priority_filter)

    query += " ORDER BY priority DESC, reported_date DESC"

    try:
        rows = run_query(query, params, fetch_all=True)
        concerns = [_production_to_json(row) for row in rows]
        return success({"concerns": concerns, "total": len(concerns)})
    except Exception as e:
        return failure(f"Failed to fetch production concerns: {e}", 500)


@production_bp.route("/concerns/<production_id>", methods=["GET"])
@token_required
def get_production_concern(current_user_id, production_id):
    """Get a single production concern by ID."""
    user = get_user(current_user_id)
    if not _accessible_roles(user):
        return failure("Access denied", 403)

    query = """
        SELECT production_id, show_id, shot_id, concern_type, concern_description, 
               status, priority, assigned_to, reported_by, reported_date, due_date, 
               resolved_date, planned_resolution, actual_resolution, impact_area, 
               estimated_effort, actual_effort, comments, attachments_url, department, 
               created_at, updated_at, updated_by
        FROM production_data
        WHERE production_id = %s
    """

    try:
        rows = run_query(query, [production_id], fetch_all=True)
        if not rows:
            return failure("Concern not found", 404)
        concern = _production_to_json(rows[0])
        return success({"concern": concern})
    except Exception as e:
        return failure(f"Failed to fetch concern: {e}", 500)


@production_bp.route("/concerns", methods=["POST"])
@token_required
def create_production_concern(current_user_id):
    """Create a new production concern."""
    user = get_user(current_user_id)
    if not _can_edit_concern(user):
        return failure("Access denied", 403)

    data = request.get_json() or {}
    show_id = data.get("showId", "")
    shot_id = data.get("shotId")
    concern_type = data.get("concernType", "")
    concern_description = data.get("concernDescription", "")
    status = data.get("status", "Open")
    priority = data.get("priority", "Medium")
    assigned_to = data.get("assignedTo")
    due_date = data.get("dueDate")
    planned_resolution = data.get("plannedResolution", "")
    impact_area = data.get("impactArea", "")

    if not show_id or not concern_type:
        return failure("showId and concernType are required", 400)

    production_id = generate_prefixed_id("production_data", "production_id", "PROD", 0)

    query = """
        INSERT INTO production_data 
        (production_id, show_id, shot_id, concern_type, concern_description, status, 
         priority, assigned_to, reported_by, due_date, planned_resolution, impact_area, department)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """

    try:
        run_query(
            query,
            [
                production_id,
                show_id,
                shot_id,
                concern_type,
                concern_description,
                status,
                priority,
                assigned_to,
                current_user_id,
                due_date,
                planned_resolution,
                impact_area,
                "Production",
            ],
        )
        write_activity_log(
            current_user_id,
            "Production",
            "CREATE",
            "Production Concern",
            production_id,
            {"status": status, "priority": priority},
        )
        return success(
            {"productionId": production_id, "message": "Concern created successfully"},
            201,
        )
    except Exception as e:
        return failure(f"Failed to create concern: {e}", 500)


@production_bp.route("/concerns/<production_id>", methods=["PUT"])
@token_required
def update_production_concern(current_user_id, production_id):
    """Update an existing production concern (editable cells)."""
    user = get_user(current_user_id)
    if not _can_edit_concern(user):
        return failure("Access denied", 403)

    data = request.get_json() or {}

    # Allowed editable fields
    updates = []
    params = []

    editable_fields = {
        "concernType": "concern_type",
        "concernDescription": "concern_description",
        "status": "status",
        "priority": "priority",
        "assignedTo": "assigned_to",
        "dueDate": "due_date",
        "resolvedDate": "resolved_date",
        "plannedResolution": "planned_resolution",
        "actualResolution": "actual_resolution",
        "impactArea": "impact_area",
        "estimatedEffort": "estimated_effort",
        "actualEffort": "actual_effort",
        "comments": "comments",
        "attachmentsUrl": "attachments_url",
    }

    for client_key, db_column in editable_fields.items():
        if client_key in data:
            updates.append(f"{db_column} = %s")
            params.append(data[client_key])

    if not updates:
        return failure("No valid fields to update", 400)

    updates.append("updated_at = CURRENT_TIMESTAMP")
    updates.append("updated_by = %s")
    params.append(current_user_id)

    params.append(production_id)

    query = f"""
        UPDATE production_data
        SET {", ".join(updates)}
        WHERE production_id = %s
    """

    try:
        run_query(query, params)
        write_activity_log(
            current_user_id,
            "Production",
            "UPDATE",
            "Production Concern",
            production_id,
            {"fields": list(data.keys()), "values": data},
        )
        return success({"message": "Concern updated successfully"})
    except Exception as e:
        return failure(f"Failed to update concern: {e}", 500)


@production_bp.route("/concerns/<production_id>", methods=["DELETE"])
@token_required
def delete_production_concern(current_user_id, production_id):
    """Delete a production concern."""
    user = get_user(current_user_id)
    if not _can_edit_concern(user):
        return failure("Access denied", 403)

    query = "DELETE FROM production_data WHERE production_id = %s"

    try:
        run_query(query, [production_id])
        write_activity_log(
            current_user_id,
            "Production",
            "DELETE",
            "Production Concern",
            production_id,
        )
        return success({"message": "Concern deleted successfully"})
    except Exception as e:
        return failure(f"Failed to delete concern: {e}", 500)


@production_bp.route("/concerns/bulk-upsert", methods=["POST"])
@token_required
def bulk_upsert_concerns(current_user_id):
    """Bulk create/update production concerns (from Excel import)."""
    user = get_user(current_user_id)
    if not _can_edit_concern(user):
        return failure("Access denied", 403)

    data = request.get_json() or {}
    rows = data.get("rows", [])
    show_id = data.get("showId", "")

    if not rows or not show_id:
        return failure("rows and showId are required", 400)

    created_count = 0
    updated_count = 0
    errors = []

    for idx, row in enumerate(rows):
        try:
            production_id = row.get("productionId")
            concern_type = row.get("concernType", "")
            concern_description = row.get("concernDescription", "")
            status = row.get("status", "Open")
            priority = row.get("priority", "Medium")
            assigned_to = row.get("assignedTo")
            shot_id = row.get("shotId")

            if not concern_type:
                errors.append(
                    {
                        "row": idx,
                        "error": "concernType is required",
                    }
                )
                continue

            if production_id:
                # Update existing
                query = """
                    UPDATE production_data
                    SET concern_type = %s, concern_description = %s, status = %s,
                        priority = %s, assigned_to = %s, updated_at = CURRENT_TIMESTAMP,
                        updated_by = %s
                    WHERE production_id = %s
                """
                run_query(
                    query,
                    [
                        concern_type,
                        concern_description,
                        status,
                        priority,
                        assigned_to,
                        current_user_id,
                        production_id,
                    ],
                )
                updated_count += 1
            else:
                # Create new
                production_id = generate_prefixed_id(
                    "production_data", "production_id", "PROD", 0
                )
                query = """
                    INSERT INTO production_data 
                    (production_id, show_id, shot_id, concern_type, concern_description, 
                     status, priority, assigned_to, reported_by, department)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """
                run_query(
                    query,
                    [
                        production_id,
                        show_id,
                        shot_id,
                        concern_type,
                        concern_description,
                        status,
                        priority,
                        assigned_to,
                        current_user_id,
                        "Production",
                    ],
                )
                created_count += 1

        except Exception as e:
            errors.append(
                {
                    "row": idx,
                    "error": str(e),
                }
            )

    return success(
        {
            "created": created_count,
            "updated": updated_count,
            "errors": errors,
            "total": created_count + updated_count,
        }
    )
