"""Lookup values for workflow dropdowns (statuses, artist levels, ...).

Roles and departments are NOT stored here: they have their own ``roles`` and
``departments`` tables (see users/repository.py).
"""

from common.db_utils import run_query


ARTIST_LEVEL_CATEGORY = "artistLevel"
SHOT_STATUS_CATEGORY = "shotStatus"
SUPERVISOR_STATUS_CATEGORY = "supervisorStatus"
ARTIST_STATUS_CATEGORY = "artistStatus"
BROAD_ACCESS_ROLE_CATEGORY = "broadAccessRole"
CURRENCY_CATEGORY = "currency"


def ensure_options_table():
    run_query(
        """
        CREATE TABLE IF NOT EXISTS app_option_values (
            id INT AUTO_INCREMENT PRIMARY KEY,
            category VARCHAR(64) NOT NULL,
            value VARCHAR(120) NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY uk_category_value (category, value),
            INDEX idx_category (category)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )


def upsert_option(category, value):
    normalized = (value or "").strip()
    if not normalized:
        return

    ensure_options_table()
    run_query(
        """
        INSERT IGNORE INTO app_option_values (category, value)
        VALUES (%s, %s)
        """,
        (category, normalized),
    )


def seed_options(category, values):
    ensure_options_table()
    for value in values:
        upsert_option(category, value)


def list_options(category):
    ensure_options_table()
    rows = run_query(
        """
        SELECT value
        FROM app_option_values
        WHERE category = %s
        ORDER BY value
        """,
        (category,),
        fetch_all=True,
    ) or []
    return [(r.get("value") or "").strip() for r in rows if (r.get("value") or "").strip()]


def _distinct_grid_currencies():
    rows = run_query(
        "SELECT DISTINCT TRIM(currency) AS v FROM production_grid "
        "WHERE currency IS NOT NULL AND TRIM(currency) <> ''",
        fetch_all=True,
    ) or []
    return [r["v"] for r in rows]


def list_currencies():
    """Every currency offered in the application: the defaults, the ones users
    added (``app_option_values``) and any that only exist on imported rows."""
    from common.constants import DEFAULT_CURRENCIES

    seed_options(CURRENCY_CATEGORY, DEFAULT_CURRENCIES)
    ordered = []
    seen = set()
    for value in (
        list(DEFAULT_CURRENCIES)
        + list_options(CURRENCY_CATEGORY)
        + sorted(_distinct_grid_currencies(), key=str.lower)
    ):
        key = value.lower()
        if key not in seen:
            seen.add(key)
            ordered.append(value)
    return ordered


def canonical_currency(value, currencies):
    """``value`` as the currency list spells it, or None when it isn't there."""
    wanted = " ".join(str(value or "").split()).lower()
    return next((c for c in currencies if c.lower() == wanted), None)


def effective_pipeline_departments():
    """Every shot-pipeline department (``departments.is_pipeline = 1``),
    including ones added at runtime. Create/upsert validation uses this."""
    from users.repository import list_department_names

    return list_department_names(pipeline_only=True)
