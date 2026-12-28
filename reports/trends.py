"""Team-wise trends for the Reports chart: shows, shots or clients per day
(week / month view) or per month (year view).

* A *team* is a shot-pipeline department, as in the Teams module.
* A shot belongs to the day it was allocated (``shots.allocated_date``), the
  same date every other report filters on. Shots without one are in no period.
* Every number is a distinct count, so nothing is counted twice: a ROTO,PAINT
  shot counts once for each team and once in the combined figure, and a client
  with ten shots in a period is one client.
* Period totals are counted over the whole period, not added up from the days:
  a client active on three days is still one client that week.
"""

import calendar
from datetime import date, timedelta

from common.constants import BROAD_ACCESS_ROLES
from common.db_utils import run_query

PERIODS = ("week", "month", "year")

# Metric -> the column(s) whose distinct values are counted. A shot is a Shot
# ID within a show (its ROTO row and its PAINT row are one shot), the same
# rule as Active Shows.
METRICS = {
    "shows": ("s.show_id",),
    "shots": ("s.show_id", "s.shot_code"),
    "clients": ("sh.client_id",),
}


def period_bounds(period, anchor):
    """First and last day of the Monday-based week / month / year of ``anchor``."""
    if period == "week":
        start = anchor - timedelta(days=anchor.weekday())
        return start, start + timedelta(days=6)
    if period == "month":
        last = calendar.monthrange(anchor.year, anchor.month)[1]
        return anchor.replace(day=1), anchor.replace(day=last)
    if period == "year":
        return date(anchor.year, 1, 1), date(anchor.year, 12, 31)
    raise ValueError(f"Unknown period: {period}")


def bucket_dates(period, start, end):
    """The date each point on the X-axis starts at, with no gaps."""
    if period == "year":
        return [date(start.year, month, 1) for month in range(1, 13)]
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def visible_teams(user, departments):
    """Teams this user may see; the same rule as the Reports screen.

    Broad-access roles see every team, others only their own. A user outside
    the pipeline who was granted Reports has no team, so sees them all.
    """
    if user["role"] not in BROAD_ACCESS_ROLES and user["department"] in departments:
        return [user["department"]]
    return list(departments)


def _fetch_counts(period, metric, teams, start, end):
    """One row per bucket that has shots, plus the ROLLUP row (bucket NULL)
    holding the distinct counts of the whole period."""
    bucket = "MONTH(s.allocated_date)" if period == "year" else "DATE(s.allocated_date)"
    first, *rest = METRICS[metric]
    # Tolerates "ROTO, PAINT" as well as "ROTO,PAINT".
    in_team = "FIND_IN_SET(%s, REPLACE(s.department, ', ', ','))"

    # COUNT(DISTINCT ...) skips NULLs, so a shot outside the team is ignored.
    team_counts = ", ".join(
        f"COUNT(DISTINCT {', '.join([f'CASE WHEN {in_team} THEN {first} END', *rest])}) AS t{i}"
        for i in range(len(teams))
    )
    return run_query(
        f"""
        SELECT {bucket} AS bucket,
               COUNT(DISTINCT {', '.join(METRICS[metric])}) AS combined,
               {team_counts}
        FROM shots s
        JOIN shows sh ON s.show_id = sh.show_id
        WHERE s.allocated_date >= %s AND s.allocated_date < %s
          AND ({' OR '.join([in_team] * len(teams))})
        GROUP BY bucket WITH ROLLUP
        """,
        (*teams, start, end + timedelta(days=1), *teams),
        fetch_all=True,
    ) or []


def build_trends(period, metric, teams, anchor):
    """Chart payload: every bucket of the period is present, 0 when empty."""
    start, end = period_bounds(period, anchor)
    buckets = bucket_dates(period, start, end)
    rows = _fetch_counts(period, metric, teams, start, end) if teams else []
    by_bucket = {row["bucket"]: row for row in rows}

    def series(column):
        keys = [b.month if period == "year" else b for b in buckets]
        return {
            "values": [int(by_bucket.get(key, {}).get(column) or 0) for key in keys],
            "total": int(by_bucket.get(None, {}).get(column) or 0),
        }

    return {
        "period": period,
        "metric": metric,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "buckets": [b.isoformat() for b in buckets],
        "teams": [{"team": team, **series(f"t{i}")} for i, team in enumerate(teams)],
        "combined": series("combined"),
    }
