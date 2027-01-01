"""Team-wise trends for the Reports chart: shows, shots or clients per day
(week / month view) or per month (year view).

* A *team* is a shot-pipeline department, as in the Teams module.
* The data is Production Management: rows whose Client Status is Delivered or
  WIP, placed on the X-axis by their Shots Received Date. Rows without one are
  in no period.
* Every number is a distinct count, so nothing is counted twice: a ROTO,PAINT
  shot counts once for each team and once in the combined figure, and a client
  with ten shots in a period is one client.
* Period totals are counted over the whole period, not added up from the days:
  a client active on three days is still one client that week.
"""

import calendar
from collections import defaultdict
from datetime import date, timedelta

from bidding.active_shows import split_package
from common.constants import BROAD_ACCESS_ROLES
from common.db_utils import run_query
from production.grid_filters import normalize_grid_tasks, repair_stored_month_day

PERIODS = ("week", "month", "year")

METRICS = ("shows", "shots", "clients")


def _key(text):
    return " ".join(str(text or "").split()).lower()


def _identity(metric, row):
    """What a row counts as, or None when it has no value for the metric.

    The packages of a show are one show and a shot is a Shot ID within it (its
    ROTO row and its PAINT row are one shot), the same rules as Active Shows.
    """
    client = _key(row.get("client_name"))
    if metric == "clients":
        return client or None
    show = _key(split_package(row.get("show_name"))[0])
    if metric == "shows":
        return (client, show) if show else None
    code = _key(row.get("shot_code"))
    return (client, show, code) if code else (client, show, row["grid_id"], "row")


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


def _fetch_rows():
    # LIKE: the grid keeps the sheet's spelling, e.g. "Delivererd".
    return run_query(
        """
        SELECT grid_id, client_name, show_name, shot_code, tasks,
               shots_received_date
        FROM production_grid
        WHERE shots_received_date IS NOT NULL
          AND (LOWER(TRIM(status)) = 'wip' OR LOWER(TRIM(status)) LIKE %s)
        """,
        ("deliver%",),
        fetch_all=True,
    ) or []


def _collect(period, metric, teams, start, end):
    """{(bucket or None for the whole period, team or None for all): {items}}"""
    wanted = {" ".join(t.upper().split()): t for t in teams}
    found = defaultdict(set)
    for row in _fetch_rows() if teams else []:
        # The date the grid shows: old imports hold the day in the year.
        day = repair_stored_month_day(row["shots_received_date"])
        if day is None or not start <= day <= end:
            continue
        item = _identity(metric, row)
        tasks = [t.strip() for t in normalize_grid_tasks(row.get("tasks")).split(",")]
        row_teams = [wanted[t] for t in tasks if t in wanted]
        if item is None or not row_teams:
            continue
        for bucket in (day.month if period == "year" else day, None):
            for team in (*row_teams, None):
                found[bucket, team].add(item)
    return found


def build_trends(period, metric, teams, anchor):
    """Chart payload: every bucket of the period is present, 0 when empty."""
    start, end = period_bounds(period, anchor)
    buckets = bucket_dates(period, start, end)
    found = _collect(period, metric, teams, start, end)

    def series(team):
        keys = [b.month if period == "year" else b for b in buckets]
        return {
            "values": [len(found.get((key, team), ())) for key in keys],
            "total": len(found.get((None, team), ())),
        }

    return {
        "period": period,
        "metric": metric,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "buckets": [b.isoformat() for b in buckets],
        "teams": [{"team": team, **series(team)} for team in teams],
        "combined": series(None),
    }
