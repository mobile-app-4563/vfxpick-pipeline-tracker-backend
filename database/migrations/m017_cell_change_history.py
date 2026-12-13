"""Migration 017: cell-level change history for the spreadsheet grids.

Creates ``cell_change_history`` (see common/cell_history.py), which records
every committed cell edit on the Production Management and Projects grids:
grid, row, field, old value, new value, who and when.
"""

from common.cell_history import CREATE_TABLE_SQL

VERSION = "017_cell_change_history"


def apply(cursor):
    cursor.execute(CREATE_TABLE_SQL)
