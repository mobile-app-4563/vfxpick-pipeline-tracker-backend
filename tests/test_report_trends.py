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
    def test_distinct_counts_by_received_date(self):
        def row(i, client, show, shot, tasks, day):
            return {"grid_id": f"GRID{i}", "client_name": client, "show_name": show,
                    "shot_code": shot, "tasks": tasks, "shots_received_date": day}

        rows = [
            row(1, "120", "K_Pkg_1", "S1", "Roto", date(2026, 3, 2)),
            row(2, "120", "K_Pkg_2", "S1", "Paint", date(2026, 3, 9)),
            row(3, "120", "K_Pkg_2", "S2", "Roto", date(2026, 5, 9)),
            row(4, "271", "RC", "S1", "Roto, Paint", date(2026, 5, 9)),
            row(5, "999", "Other", "S1", "Camera Track", date(2026, 5, 9)),
            row(6, "999", "Old", "S1", "Roto", date(2024, 5, 9)),
        ]

        def trends(metric):
            with patch.object(t, "run_query", return_value=rows):
                return t.build_trends("year", metric, ["ROTO", "PAINT"], date(2026, 6, 1))

        data = trends("clients")
        roto, paint = data["teams"]
        self.assertEqual(roto["values"], [0, 0, 1, 0, 2, 0, 0, 0, 0, 0, 0, 0])
        self.assertEqual(paint["values"], [0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0, 0])
        self.assertEqual((roto["total"], data["combined"]["total"]), (2, 2))
        self.assertEqual(trends("shows")["combined"]["total"], 2)
        self.assertEqual(trends("shots")["combined"]["total"], 3)

    def test_no_rows_or_no_teams(self):
        with patch.object(t, "run_query", return_value=[]):
            data = t.build_trends("week", "shots", ["ROTO"], date(2026, 6, 1))
        self.assertEqual(data["teams"][0]["values"], [0] * 7)
        self.assertEqual(t.build_trends("week", "shots", [], date(2026, 6, 1))["teams"], [])


if __name__ == "__main__":
    unittest.main()
