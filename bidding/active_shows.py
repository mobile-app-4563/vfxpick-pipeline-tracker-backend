"""Active Shows: production-grid rows whose Client Status is WIP, one line per
client delivery (Client + Show + Pkg).

The grid's Show text carries the package, e.g. ``Shiver_Pkg_4``. It is split
here into Show ``Shiver`` and Pkg ``Pkg_4`` so that several packages of one
show count as a single active show.
"""

import re

from common.constants import ACTIVE_SHOW_STATUS
from common.db_utils import run_query
from production.grid_filters import normalize_grid_tasks, repair_stored_month_day

# Columns of the department table above the Active Shows grid.
SUMMARY_DEPARTMENTS = ("ROTO", "PAINT", "MM", "COMP", "CGI")
_TASK_SEPARATOR = re.compile(r"[,/&+]")

_PACKAGE_SUFFIX = re.compile(
    r"^(?P<show>.*?)[\s_\-]*\b(?P<pkg>(?:pkg|package)[\s_\-.]*\d+.*)$", re.IGNORECASE
)
_NON_ALNUM = re.compile(r"[^a-z0-9]")
_DIGITS = re.compile(r"(\d+)")


def split_package(show_text):
    """``"TRUCKS_14719_Pkg_10"`` -> ``("TRUCKS_14719", "Pkg_10")``.

    A name without a package suffix is all show: ``"RC"`` -> ``("RC", "")``.
    """
    text = " ".join(str(show_text or "").split())
    # "_" is a word character, so \b needs a real boundary in front of "Pkg".
    match = _PACKAGE_SUFFIX.match(text.replace("_", " "))
    if not match or not match["show"].strip():
        return text, ""
    # Same length as ``text`` (only "_" was swapped), so positions carry over.
    return text[: match.end("show")], text[match.start("pkg"):]


def _key(text):
    return " ".join(str(text or "").split()).lower()


def _natural(text):
    """Sort key that puts Pkg_2 before Pkg_10."""
    return [
        (0, int(part), "") if part.isdigit() else (1, 0, part)
        for part in _DIGITS.split(_key(text))
        if part
    ]


def _departments_of(tasks):
    """Summary departments of a Tasks cell. CGI has its own column here,
    although the grid's department filter counts it as COMP."""
    found = set()
    for part in _TASK_SEPARATOR.split(str(tasks or "")):
        if part.strip().upper() == "CGI":
            found.add("CGI")
        else:
            found.update(t.strip() for t in normalize_grid_tasks(part).split(","))
    return found.intersection(SUMMARY_DEPARTMENTS)


def fetch_wip_rows():
    """The columns Active Shows needs, for WIP rows only."""
    return run_query(
        """
        SELECT grid_id, client_name, show_name, tasks, eta, shot_code,
               shot_mandays
        FROM production_grid
        WHERE LOWER(TRIM(status)) = %s
        """,
        (ACTIVE_SHOW_STATUS,),
        fetch_all=True,
    ) or []


def group_rows(rows):
    """One entry per Client + Show + Pkg. Shows are kept together and their
    packages run from the earliest to the latest (Pkg_1, Pkg_2, ... Pkg_10).

    * ``totalShots`` counts distinct Shot IDs: a shot with a ROTO and a PAINT
      row is one shot. Rows without a Shot ID count one each.
    * ``eta`` is the earliest ETA of the group's WIP rows.
    * ``tasks`` lists each department once.
    * ``departments`` holds the man-days and earliest ETA per department.
    """
    groups = {}
    for row in rows:
        client = " ".join(str(row.get("client_name") or "").split())
        show, pkg = split_package(row.get("show_name"))
        key = (_key(client), _key(show), _NON_ALNUM.sub("", pkg.lower()))
        group = groups.setdefault(
            key,
            {"client": client, "show": show, "pkg": pkg,
             "tasks": [], "eta": None, "shots": set(), "departments": {}},
        )
        for task in normalize_grid_tasks(row.get("tasks")).split(","):
            task = task.strip()
            if task and task not in group["tasks"]:
                group["tasks"].append(task)
        eta = repair_stored_month_day(row.get("eta"))
        if eta is not None and (group["eta"] is None or eta < group["eta"]):
            group["eta"] = eta
        for name in _departments_of(row.get("tasks")):
            department = group["departments"].setdefault(
                name, {"mandays": 0.0, "eta": None}
            )
            department["mandays"] += float(row.get("shot_mandays") or 0)
            day = eta.isoformat() if eta else None
            if day and (department["eta"] is None or day < department["eta"]):
                department["eta"] = day
        code = _key(row.get("shot_code"))
        group["shots"].add(("shot", code) if code else ("row", row.get("grid_id")))

    result = [
        {
            "client": g["client"],
            "show": g["show"],
            "pkg": g["pkg"],
            "tasks": ", ".join(sorted(g["tasks"])),
            "eta": g["eta"].isoformat() if g["eta"] else None,
            "totalShots": len(g["shots"]),
            "departments": g["departments"],
        }
        for g in groups.values()
    ]
    result.sort(
        key=lambda g: (
            _natural(g["show"]),
            _natural(g["client"]),
            _natural(g["pkg"]),
        )
    )
    return result


def filter_groups(groups, search="", client="", task=""):
    """Rows matching every given filter. ``search`` looks in Client, Show, Pkg
    and Tasks; ``client`` and ``task`` match exactly (any letter case)."""
    query = _key(search)
    client = _key(client)
    task = _key(task)

    def matches(g):
        if client and _key(g["client"]) != client:
            return False
        if task and task not in [t.strip().lower() for t in g["tasks"].split(",")]:
            return False
        if query:
            text = " ".join((g["client"], g["show"], g["pkg"], g["tasks"]))
            # "Shiver_Pkg_4" (as typed in the grid) finds Shiver + Pkg_4 too.
            compact = _NON_ALNUM.sub("", query)
            return query in text.lower() or bool(
                compact and compact in _NON_ALNUM.sub("", text.lower())
            )
        return True

    return [g for g in groups if matches(g)]


def summarize(groups):
    """Totals for the three cards, over every filtered row (not one page)."""
    return {
        "activeClients": len({_key(g["client"]) for g in groups if g["client"]}),
        "activeShows": len(
            {(_key(g["client"]), _key(g["show"])) for g in groups if g["show"]}
        ),
        "activeShots": sum(g["totalShots"] for g in groups),
    }


def summarize_departments(groups):
    """Shows, man-days and earliest ETA per department, over every filtered
    row. Work on two departments counts for both."""
    result = []
    for name in SUMMARY_DEPARTMENTS:
        active = [g for g in groups if name in g["departments"]]
        etas = [g["departments"][name]["eta"] for g in active]
        result.append({
            "department": name,
            "totalShows": len({(_key(g["client"]), _key(g["show"])) for g in active}),
            "mandays": round(sum(g["departments"][name]["mandays"] for g in active), 2),
            "eta": min((e for e in etas if e), default=None),
        })
    return result


def filter_options(groups):
    clients = {}
    tasks = set()
    for g in groups:
        if g["client"]:
            clients.setdefault(_key(g["client"]), g["client"])
        tasks.update(t.strip() for t in g["tasks"].split(",") if t.strip())
    return {
        "clients": sorted(clients.values(), key=_natural),
        "tasks": sorted(tasks),
    }
