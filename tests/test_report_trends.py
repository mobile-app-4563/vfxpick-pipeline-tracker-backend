"""Reports trend periods, team visibility and zero-filling. Run: python -m unittest"""

import unittest
from datetime import date
from unittest.mock import patch

from reports import trends as t


class Periods(unittest.TestCase):
    def test_week_is_monday_to_sunday(self):
        for day in (date(2026, 12, 28), date(2026, 12, 31), date(2027, 1, 3)):
            start, end = t.period_bounds("week", day)
            self.assertEqual((start, end), (date(2026, 12, 28), date(2027, 1, 3)))
            self.assertEqual(len(t.bucket_dates("week", start, end)), 7)

    def test_month_has_every_date(self):
        for day, count in {
            date(2026, 2, 10): 28, date(2028, 2, 10): 29,
            date(2026, 4, 30): 30, date(2026, 12, 31): 31,
        }.items():
            buckets = t.bucket_dates("month", *t.period_bounds("month", day))
            self.assertEqual(len(buckets), count)
            self.assertEqual((buckets[0].day, buckets[-1].day), (1, count))

    def test_year_has_twelve_months(self):
        buckets = t.bucket_dates("year", *t.period_bounds("year", date(2026, 6, 5)))
        self.assertEqual([b.month for b in buckets], list(range(1, 13)))


class Teams(unittest.TestCase):
    def test_visibility(self):
        depts = ["ROTO", "PAINT"]
        for role, department, expected in (
            ("Admin", "Production", depts),
            ("Production", "ROTO", depts),
            ("Supervisor", "ROTO", ["ROTO"]),
            ("Coordinator", "Accounts", depts),
        ):
            user = {"role": role, "department": department}
            self.assertEqual(t.visible_teams(user, depts), expected)


class Payload(unittest.TestCase):
    def test_empty_buckets_are_zero_and_totals_come_from_rollup(self):
        rows = [
            {"bucket": 3, "combined": 2, "t0": 2, "t1": 1},
            {"bucket": 5, "combined": 2, "t0": 2, "t1": 0},
            {"bucket": None, "combined": 2, "t0": 2, "t1": 1},
        ]
        with patch.object(t, "run_query", return_value=rows):
            data = t.build_trends("year", "clients", ["ROTO", "PAINT"], date(2026, 6, 1))
        roto, paint = data["teams"]
        self.assertEqual(roto["values"], [0, 0, 2, 0, 2, 0, 0, 0, 0, 0, 0, 0])
        self.assertEqual(paint["values"], [0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0])
        self.assertEqual((roto["total"], data["combined"]["total"]), (2, 2))

    def test_no_rows_or_no_teams(self):
        with patch.object(t, "run_query", return_value=[]):
            data = t.build_trends("week", "shots", ["ROTO"], date(2026, 6, 1))
        self.assertEqual(data["teams"][0]["values"], [0] * 7)
        self.assertEqual(t.build_trends("week", "shots", [], date(2026, 6, 1))["teams"], [])


if __name__ == "__main__":
    unittest.main()
