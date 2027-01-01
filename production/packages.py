"""Packages and per-package S.No for the Production Management grid.

A *package* is one delivery a client sends (e.g. ``14903_Brand2pt0_Pkg_1``).
Every production_grid row belongs to exactly one package (``package_id``)
and carries ``s_no``: its 1..N display position *inside that package*.

Rules (see database/migration_018_production_packages.sql):

* ``grid_id`` is the row's immutable identity. Saves, bulk edits, history,
  presence locks and deletes all use it, never ``s_no``.
* ``s_no`` is only a display sequence. Inserting a row between S.No 2 and 3
  gives the new row 3 and shifts 3..N to 4..N+1 inside the same package;
  deleting compacts the package back to 1..N. Other packages never move.
* Rows are grouped by ``package_id``, never by Shot ID (one shot has a row per
  task inside a package).
* ``package_id`` always agrees with the row's Client + Show: changing either
  moves the row to the matching package (:func:`regroup_rows`), so a package
  header never sits above rows of another Show.

Every helper here takes an open cursor (``dictionary=True``) and runs inside
the caller's transaction. Writers lock the package row first
(:func:`lock_package`) so two coordinators inserting into the same package
are serialised and can never hand out the same S.No. Reads made after that
lock are locking reads (``FOR UPDATE``): under REPEATABLE READ a plain read
returns the snapshot from before the lock and would miss a concurrent
insert's committed shift.
"""

PACKAGES_TABLE = "production_packages"

# Grid order: newest package first, then S.No inside the package.
# (Rows that somehow have no package sink to the bottom.)
GRID_ORDER_SQL = (
    "ORDER BY (p.id IS NULL) ASC, p.received_date DESC, p.id DESC, "
    "g.s_no ASC, CAST(SUBSTRING(g.grid_id, 5) AS UNSIGNED) ASC"
)


def clean(value):
    """Trimmed text, or '' for blank (same as SQL ``TRIM``, which the
    migration used to name the packages it backfilled)."""
    if value is None:
        return ""
    return str(value).strip()


def package_key(client_name, package_name):
    """Case/whitespace-insensitive identity used to match imported rows."""
    return (clean(client_name).lower(), clean(package_name).lower())


def find_package(cursor, client_name, package_name):
    """Newest package with this client + name, or None."""
    cursor.execute(
        f"SELECT id FROM {PACKAGES_TABLE} "
        "WHERE COALESCE(client_name, '') = %s AND COALESCE(package_name, '') = %s "
        "ORDER BY id DESC LIMIT 1",
        (clean(client_name), clean(package_name)),
    )
    row = cursor.fetchone()
    return int(row["id"]) if row else None


def create_package(cursor, client_name, package_name, received_date=None,
                   coordinator=None, month=None, client_for_ref=None):
    cursor.execute(
        f"INSERT INTO {PACKAGES_TABLE} "
        "(client_name, package_name, received_date, coordinator, month, client_for_ref) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (
            clean(client_name),
            clean(package_name),
            received_date,
            coordinator,
            month,
            client_for_ref,
        ),
    )
    return int(cursor.lastrowid)


def find_or_create_package(cursor, client_name, package_name, **fields):
    package_id = find_package(cursor, client_name, package_name)
    if package_id is not None:
        return package_id, False
    return create_package(cursor, client_name, package_name, **fields), True


def lock_package(cursor, package_id):
    """Lock the package row for this transaction. Returns False if missing."""
    cursor.execute(
        f"SELECT id FROM {PACKAGES_TABLE} WHERE id = %s FOR UPDATE",
        (package_id,),
    )
    return cursor.fetchone() is not None


def next_s_no(cursor, package_id):
    """S.No for a row appended at the end of the package (lock first)."""
    cursor.execute(
        "SELECT COALESCE(MAX(s_no), 0) AS n FROM production_grid "
        "WHERE package_id = %s FOR UPDATE",
        (package_id,),
    )
    row = cursor.fetchone() or {}
    return int(row.get("n") or 0) + 1


def open_gap(cursor, package_id, at_s_no):
    """Shift S.No >= ``at_s_no`` down by one so a new row can take it.

    Returns the ``[{"id", "sNo"}]`` of every row that moved.
    """
    cursor.execute(
        "SELECT grid_id, s_no FROM production_grid "
        "WHERE package_id = %s AND s_no >= %s FOR UPDATE",
        (package_id, at_s_no),
    )
    moved = [
        {"id": r["grid_id"], "sNo": int(r["s_no"]) + 1}
        for r in (cursor.fetchall() or [])
    ]
    cursor.execute(
        "UPDATE production_grid SET s_no = s_no + 1 "
        "WHERE package_id = %s AND s_no >= %s ORDER BY s_no DESC",
        (package_id, at_s_no),
    )
    return moved


def renumber_package(cursor, package_id):
    """Compact a package's S.No back to 1..N (after deletes / repairs).

    Keeps the current order. Returns the ``[{"id", "sNo"}]`` that changed.
    """
    cursor.execute(
        "SELECT grid_id, s_no FROM production_grid WHERE package_id = %s "
        "ORDER BY s_no IS NULL, s_no, CAST(SUBSTRING(grid_id, 5) AS UNSIGNED) "
        "FOR UPDATE",
        (package_id,),
    )
    rows = cursor.fetchall() or []
    changed = []
    for index, row in enumerate(rows, start=1):
        if row.get("s_no") != index:
            changed.append({"id": row["grid_id"], "sNo": index})
    if changed:
        cursor.executemany(
            "UPDATE production_grid SET s_no = %s WHERE grid_id = %s",
            [(c["sNo"], c["id"]) for c in changed],
        )
    return changed


def delete_if_empty(cursor, package_id):
    cursor.execute(
        f"DELETE FROM {PACKAGES_TABLE} WHERE id = %s AND NOT EXISTS "
        "(SELECT 1 FROM production_grid WHERE package_id = %s)",
        (package_id, package_id),
    )


def refresh_received_date(cursor, package_id):
    """Package received date = the earliest Shots Received Date of its rows."""
    cursor.execute(
        f"UPDATE {PACKAGES_TABLE} p SET received_date = ("
        "SELECT MIN(g.shots_received_date) FROM production_grid g "
        "WHERE g.package_id = p.id) WHERE p.id = %s",
        (package_id,),
    )


def belongs_to(client_name, show_name, package):
    """True when Client + Show name this package (a ``production_packages``
    row). A blank Client or Show says nothing, so it never contradicts it."""
    client, show = package_key(client_name, show_name)
    package_client, package_show = package_key(
        package.get("client_name"), package.get("package_name")
    )
    return (not client or client == package_client) and (
        not show or show == package_show
    )


def regroup_rows(cursor, grid_ids):
    """Move rows whose Client / Show no longer match their package.

    Each goes to the end of the package of its Client + Show (created when
    there is none), keeping the rows' relative order. The packages they leave
    are compacted back to 1..N, or removed when nothing is left. Returns the
    ids that moved.
    """
    if not grid_ids:
        return []
    marks = ", ".join(["%s"] * len(grid_ids))
    cursor.execute(
        "SELECT g.grid_id, g.client_name, g.show_name, g.package_id, "
        "g.coordinator, g.month, g.client_for_ref, g.shots_received_date, "
        "p.client_name AS package_client, p.package_name "
        "FROM production_grid g "
        f"LEFT JOIN {PACKAGES_TABLE} p ON p.id = g.package_id "
        f"WHERE g.grid_id IN ({marks}) ORDER BY g.package_id, g.s_no",
        tuple(grid_ids),
    )
    moving = []
    for row in cursor.fetchall() or []:
        package = {
            "client_name": row.get("package_client"),
            "package_name": row.get("package_name"),
        }
        if row.get("package_id") is not None and belongs_to(
            row["client_name"], row["show_name"], package
        ):
            continue
        target, _ = find_or_create_package(
            cursor,
            clean(row["client_name"]) or clean(package["client_name"]),
            clean(row["show_name"]) or clean(package["package_name"]),
            received_date=row.get("shots_received_date"),
            coordinator=row.get("coordinator"),
            month=row.get("month"),
            client_for_ref=row.get("client_for_ref"),
        )
        if target != row.get("package_id"):
            moving.append((row["grid_id"], row.get("package_id"), target))

    sources = {source for _, source, _ in moving if source is not None}
    targets = {target for _, _, target in moving}
    # One fixed lock order, so two saves can't deadlock on the same packages.
    for package_id in sorted(sources | targets):
        lock_package(cursor, package_id)
    upcoming = {t: next_s_no(cursor, t) for t in targets}
    for grid_id, _, target in moving:
        cursor.execute(
            "UPDATE production_grid SET package_id = %s, s_no = %s WHERE grid_id = %s",
            (target, upcoming[target], grid_id),
        )
        upcoming[target] += 1
    for package_id in sorted(sources | targets):
        renumber_package(cursor, package_id)
        refresh_received_date(cursor, package_id)
        delete_if_empty(cursor, package_id)
    return [grid_id for grid_id, _, _ in moving]


def package_to_json(row):
    from common.db_utils import to_iso

    return {
        "packageId": int(row["id"]),
        "client": row.get("client_name") or "",
        "packageName": row.get("package_name") or "",
        "receivedDate": to_iso(row.get("received_date")),
        "coordinator": row.get("coordinator"),
        "month": row.get("month"),
        "clientForRef": row.get("client_for_ref"),
        "rowCount": int(row.get("row_count") or 0),
    }
