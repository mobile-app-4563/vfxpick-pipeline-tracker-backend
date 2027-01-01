"""Server-side filtering for the Production Management grid.

The grid used to download every row and filter in the browser. It now pages
on scroll (``limit`` / ``offset``), so the filters must run here instead,
before the page is sliced. This module is a Python port of the frontend
matching rules so a filter returns exactly the rows it used to:

* ``lib/core/utils/grid_filter_utils.dart``  -> :func:`text_contains`,
  :func:`category_matches_any`, :func:`normalize_chip`
* ``lib/modules/production_management/utils/grid_department_mapper.dart``
  -> :func:`normalize_grid_tasks`, :func:`department_matches_any`
* ``repairStoredMonthDayIso`` in ``excel_date_utils.dart``
  -> :func:`repair_stored_month_day`

Keep these in step with the Dart versions when either side changes.
"""

import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

# ─── Filter payload keys ──────────────────────────────────────────────────────
# Free-text (substring) filters: grid JSON key -> matched as text.
TEXT_FILTER_KEYS = {
    "shotCode",
    "clientForRef",
    "client",
    "show",
    "reviewNotes",
    "frames",
    "shotsReceivedDate",
    "wipEta",
    "eta",
    "deliveredOn",
    "flEta",
    "shotMandays",
    "approvedClientMd",
    "flMandays",
}

# Multi-select chip filters: grid JSON key -> list of selected options.
CHIP_FILTER_KEYS = {
    "reviewNotes",
    "status",
    "tasks",
    "coordinator",
    "workStation",
    "month",
    "currency",
}

# Chip option that stands for an empty cell.
BLANK_OPTION = "blank"

DATE_KEYS = {"shotsReceivedDate", "wipEta", "eta", "deliveredOn", "flEta"}

ALL_DEPARTMENTS = "All"

_MONTH_ABBR = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]

_NON_ALNUM = re.compile(r"[^a-z0-9]")
_TRAILING_DOT_SPACE = re.compile(r"[.\s]+$")
_WHITESPACE = re.compile(r"\s+")


# ─── Generic text matching (grid_filter_utils.dart) ──────────────────────────

def _compact(text):
    return _NON_ALNUM.sub("", text)


def normalize_chip(value):
    """Chip label -> comparison key (lower-case, no trailing dots, no spaces)."""
    lower = (value or "").lower()
    lower = _TRAILING_DOT_SPACE.sub("", lower)
    return _WHITESPACE.sub("", lower)


def text_contains(forms, query):
    """True when any text in ``forms`` contains ``query``.

    Case-insensitive substring first, then the punctuation/whitespace-
    insensitive pass ("may 25" == "May-25", "1,000" == "1000"). An empty query
    matches everything; an empty cell matches nothing.
    """
    q = (query or "").strip().lower()
    if not q:
        return True
    compact_q = _compact(q)
    for text in forms:
        if text is None:
            continue
        text = str(text)
        if not text.strip():
            continue
        lower = text.lower()
        if q in lower:
            return True
        if compact_q and compact_q in _compact(lower):
            return True
    return False


def category_matches_any(value, selected):
    """Chip matching for Status / Co ordinator / Work station / Month / Notes.

    Substring match per option; the "Blank" option matches an empty cell.
    An empty selection matches everything.
    """
    if not selected:
        return True
    text = "" if value is None else str(value)
    is_blank = not text.strip()
    for option in selected:
        if normalize_chip(option) == "blank":
            if is_blank:
                return True
            continue
        if is_blank:
            continue
        if text_contains([text], option):
            return True
    return False


# ─── Dates (excel_date_utils.dart) ───────────────────────────────────────────

def _as_date(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def repair_stored_month_day(value):
    """Port of ``repairStoredMonthDayIso``: rows saved by the old import hold
    the day in the year's last two digits (1 Aug 2025 == 25 Aug). Returns the
    date the grid actually displays, or the original date when there is
    nothing to repair."""
    d = _as_date(value)
    if d is None or d.day != 1:
        return d
    from_year = d.year % 100
    if from_year < 2 or from_year > 31:
        return d
    try:
        date(2000, d.month, from_year)  # leap year: accepts Feb 29
        return date(date.today().year, d.month, from_year)
    except ValueError:
        return d


def _date_forms(value):
    """Text forms a date cell can be matched by: ISO, the grid's
    "13-Dec-2026" label and the older "Dec-13" label."""
    d = repair_stored_month_day(value)
    if d is None:
        return [value] if value else []
    month = _MONTH_ABBR[d.month - 1]
    return [
        d.isoformat(),
        f"{d.day:02d}-{month}-{d.year:04d}",
        f"{month}-{d.day:02d}",
    ]


def _number_forms(value):
    """A float column renders as "3" on web and "3.0" on mobile; match both."""
    if value is None:
        return []
    if isinstance(value, float) and value.is_integer():
        return [str(int(value)), str(value)]
    return [str(value)]


def cell_forms(row, key):
    value = row.get(key)
    if key in DATE_KEYS:
        return _date_forms(value)
    if isinstance(value, (int, float)):
        return _number_forms(value)
    return [] if value is None else [str(value)]


# ─── Departments (grid_department_mapper.dart) ───────────────────────────────

GRID_DEPARTMENTS = ["ROTO", "PAINT", "MM", "COMP"]

GRID_TASK_ALIAS = {
    # ROTO
    "ROTO": "ROTO", "ROTOSCOPE": "ROTO", "ROTOSCOPY": "ROTO",
    "ROTOKEY": "ROTO", "ROTO KEY": "ROTO", "ROTO KEYING": "ROTO",
    "KEYING": "ROTO",
    # PAINT
    "PAINT": "PAINT", "PAINTING": "PAINT", "DIGI PAINT": "PAINT",
    "DIGITAL PAINT": "PAINT", "PREP": "PAINT", "CLEANUP": "PAINT",
    "CLEAN UP": "PAINT", "DUSTBUST": "PAINT", "DUST BUST": "PAINT",
    "WIRE REMOVAL": "PAINT", "DMP": "PAINT", "MATTE": "PAINT",
    "MATTE PAINTING": "PAINT",
    # MM
    "MM": "MM", "MATCHMOVE": "MM", "MATCH MOVE": "MM", "MATCHMOTION": "MM",
    "MATCH MOTION": "MM", "PLANAR TRACK": "MM", "PLANE TRACK": "MM",
    "3D TRACK": "MM", "MOTION TRACK": "MM", "TRACKING": "MM",
    "MODELING": "MM", "MODELLING": "MM", "RETOPO": "MM",
    "RETOPOLOGY": "MM", "RIGGING": "MM", "UV": "MM", "TEXTURE": "MM",
    "SHADING": "MM", "LOOKDEV": "MM", "LOOK DEV": "MM",
    # COMP
    "COMP": "COMP", "COMPOSITING": "COMP", "COMPOSITE": "COMP",
    "CGI": "COMP",
    # Runtime departments resolve to themselves.
    "ROTOANIM": "ROTOANIM", "ROTO ANIM": "ROTO ANIM",
    "ROTOANIMATION": "ROTOANIMATION", "ROTO ANIMATION": "ROTO ANIMATION",
    "CAMERA TRACK": "CAMERA TRACK", "CAM TRACK": "CAMERA TRACK",
    "CAMTRACK": "CAMERA TRACK", "OBJECT TRACK": "OBJECT TRACK",
    "OBJ TRACK": "OBJECT TRACK",
}

_PRESERVED_TASK_LABELS = {
    "CAMERA TRACK", "OBJECT TRACK", "ROTOANIM", "ROTO ANIM",
    "ROTOANIMATION", "ROTO ANIMATION",
}

_TASK_SEPARATOR = re.compile(r"[,/&+]|\bAND\b")
_ALIAS_KEYS_LONGEST_FIRST = sorted(GRID_TASK_ALIAS, key=len, reverse=True)
_ALIAS_PATTERNS = [
    (key, re.compile(r"(^|\s)" + re.escape(key) + r"($|\s)"))
    for key in _ALIAS_KEYS_LONGEST_FIRST
]


def _match_alias(part):
    for key, pattern in _ALIAS_PATTERNS:
        if part == key or pattern.search(part):
            return GRID_TASK_ALIAS[key]
    return None


def normalize_grid_tasks(raw):
    """Port of ``normalizeGridTasks``: free-text Tasks -> "ROTO, PAINT"."""
    value = _WHITESPACE.sub(" ", (raw or "").upper().strip())
    if not value:
        return ""
    if value in _PRESERVED_TASK_LABELS:
        return value
    parts = [p.strip() for p in _TASK_SEPARATOR.split(value) if p and p.strip()]
    if not parts:
        return value
    mapped = []
    for part in parts:
        resolved = GRID_TASK_ALIAS.get(part) or _match_alias(part) or part
        if resolved not in mapped:
            mapped.append(resolved)
    ordered = [d for d in GRID_DEPARTMENTS if d in mapped]
    ordered += sorted(m for m in mapped if m not in GRID_DEPARTMENTS)
    if len(ordered) == 1 and ordered[0] == value:
        return value
    return ", ".join(ordered)


# Words that stay upper case when a Tasks / Department value is title-cased.
_TASK_ACRONYMS = {"MM", "CGI", "FX", "VFX", "DMP", "UV", "2D", "3D", "CG"}
_TASK_WORD = re.compile(r"[A-Za-z0-9]+")


def title_case_tasks(raw):
    """Tasks the way every grid spells them: "ROTO, camera track" ->
    "Roto, Camera Track". Abbreviations (MM, CGI, ...) stay upper case and
    separators are kept as typed. None is returned unchanged.

    Port of ``titleCaseTasks`` in ``grid_department_mapper.dart``. Comparing
    tasks is case-insensitive everywhere, so only the spelling changes.
    """
    if raw is None:
        return None

    def word(match):
        text = match.group(0)
        upper = text.upper()
        return upper if upper in _TASK_ACRONYMS else upper[:1] + text[1:].lower()

    return _TASK_WORD.sub(word, str(raw).strip())


def department_matches(row_value, selected):
    """Exact (normalised) department match — ROTO never pulls in ROTOANIM."""
    value = (row_value or "").strip()
    if not value:
        return False
    wanted = normalize_chip(selected)
    if not wanted:
        return True
    return wanted in {normalize_chip(p) for p in normalize_grid_tasks(value).split(",")}


def department_matches_any(row_value, selected):
    if not selected:
        return True
    return any(department_matches(row_value, option) for option in selected)


# ─── Client Approved Cost ────────────────────────────────────────────────────
# The column is text, so a cell can hold "1200", "$1,200.50", "USD 1200" or a
# note such as "TBC". Only a cell that is exactly one amount is comparable;
# anything else never matches a cost filter (and never raises).

_AMOUNT = re.compile(
    r"(?P<prefix>[^\d.,\-]*)"
    r"(?P<number>-?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?|-?\.\d+)"
    r"(?P<suffix>.*)"
)
_RUPEE_ABBREVIATION = re.compile(r"^rs\.", re.IGNORECASE)
_CURRENCY_WORDS = {"rs", "usd", "eur", "euro", "euros", "inr", "gbp"}


def _is_currency_mark(text, currency):
    """True for the harmless text around an amount: nothing, a symbol, the
    Indian "/-" ending or a currency name. "12k" or "10 per frame" is not."""
    mark = text.strip().lower()
    if mark in ("", "/-", "/="):
        return True
    if mark in _CURRENCY_WORDS or mark == (currency or "").strip().lower():
        return True
    return len(mark) <= 2 and not any(c.isalnum() or c in ".,-/" for c in mark)


def parse_cost(value, currency=None):
    """The amount in a Client Approved Cost cell as a Decimal, else None."""
    if value is None:
        return None
    text = _RUPEE_ABBREVIATION.sub("", str(value).strip())
    match = _AMOUNT.fullmatch(text.strip())
    if not match:
        return None
    if not _is_currency_mark(match["prefix"], currency):
        return None
    if not _is_currency_mark(match["suffix"], currency):
        return None
    try:
        return Decimal(match["number"].replace(",", ""))
    except InvalidOperation:
        return None


def _parse_cost_bound(raw, label):
    if raw is None or not str(raw).strip():
        return None
    try:
        number = Decimal(str(raw).strip().replace(",", ""))
    except InvalidOperation:
        raise ValueError(f"{label} cost must be a number")
    if not number.is_finite():
        raise ValueError(f"{label} cost must be a number")
    return number


def parse_cost_filter(raw):
    """Clean ``{"min", "max", "currency"}`` or None when no bound is given.

    A currency is mandatory with a bound: amounts in different currencies are
    never compared. "Blank" selects the rows that have no currency.
    """
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError("cost must be an object")
    low = _parse_cost_bound(raw.get("min"), "Minimum")
    high = _parse_cost_bound(raw.get("max"), "Maximum")
    if low is None and high is None:
        return None
    if low is not None and high is not None and low > high:
        raise ValueError("Minimum cost cannot be greater than maximum cost")
    currency = str(raw.get("currency") or "").strip()
    if not currency:
        raise ValueError("Choose a currency to filter by cost")
    return {"min": low, "max": high, "currency": currency}


def currency_matches(value, option):
    """Exact (case-insensitive) currency match; "Blank" = no currency."""
    text = normalize_chip(value)
    wanted = normalize_chip(option)
    return not text if wanted == BLANK_OPTION else text == wanted


def cost_matches(row, cost):
    """Inclusive min / max on Client Approved Cost, within one currency."""
    if not currency_matches(row.get("currency"), cost["currency"]):
        return False
    amount = parse_cost(row.get("clientApprovedCost"), row.get("currency"))
    if amount is None:
        return False
    if cost["min"] is not None and amount < cost["min"]:
        return False
    return cost["max"] is None or amount <= cost["max"]


# ─── Request parsing + row predicate ─────────────────────────────────────────

def parse_filters(raw):
    """Parse the ``filters`` query param (JSON) into a clean dict.

    Shape: {"department": "ROTO",
            "text": {"shotCode": "abc", ...},
            "chips": {"status": ["WIP", "Hold"], ...},
            "cost": {"min": 100, "max": 500, "currency": "USD"}}
    Unknown keys and empty values are dropped. Raises ValueError on bad JSON.
    """
    if not raw:
        return {"department": ALL_DEPARTMENTS, "text": {}, "chips": {}, "cost": None}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("filters must be a JSON object")

    department = str(data.get("department") or ALL_DEPARTMENTS).strip()

    text = {}
    for key, value in (data.get("text") or {}).items():
        if key in TEXT_FILTER_KEYS and value is not None and str(value).strip():
            text[key] = str(value)

    chips = {}
    for key, values in (data.get("chips") or {}).items():
        if key not in CHIP_FILTER_KEYS or not isinstance(values, list):
            continue
        cleaned = [str(v) for v in values if v is not None and str(v).strip()]
        if cleaned:
            chips[key] = cleaned

    return {
        "department": department or ALL_DEPARTMENTS,
        "text": text,
        "chips": chips,
        "cost": parse_cost_filter(data.get("cost")),
    }


def has_active_filters(filters):
    return (
        filters["department"] != ALL_DEPARTMENTS
        or bool(filters["text"])
        or bool(filters["chips"])
        or filters.get("cost") is not None
    )


def row_matches(row, filters):
    """True when a grid JSON row (see ``_grid_to_json``) passes every filter."""
    department = filters["department"]
    if department != ALL_DEPARTMENTS and not department_matches(row.get("tasks"), department):
        return False

    for key, query in filters["text"].items():
        if not text_contains(cell_forms(row, key), query):
            return False

    for key, selected in filters["chips"].items():
        if key == "tasks":
            if not department_matches_any(row.get("tasks"), selected):
                return False
        elif key == "currency":
            # Exact, unlike the other chips: "USD" must not match "AUSD".
            if not any(currency_matches(row.get(key), o) for o in selected):
                return False
        elif not category_matches_any(row.get(key), selected):
            return False

    if filters.get("cost") is not None and not cost_matches(row, filters["cost"]):
        return False

    return True
