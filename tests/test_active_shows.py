"""Active Shows grouping, filters and totals. Run: python -m unittest"""

import unittest
from datetime import date

from bidding import active_shows as a


def row(i, client, show, tasks="Roto", eta=None, shot=None, md=0):
    return {"grid_id": f"GRID{i}", "client_name": client, "show_name": show,
            "tasks": tasks, "eta": eta, "shot_code": shot, "shot_mandays": md}


ROWS = [
    row(1, "120", "KALSHI_Pkg_1", "Roto", date(2026, 9, 9), "SH1"),
    row(2, "120", "KALSHI_Pkg_1", "Paint", date(2026, 9, 5), "sh1 "),
    row(3, "120", "Kalshi_pkg_1", "Paint", None, "SH2"),
    row(4, "120", "KALSHI_Pkg_10", "Camera Track", date(2026, 9, 20), "SH1"),
    row(5, "120", "KALSHI_Pkg_2", "Comp", date(2026, 9, 20), None),
    row(6, "120", "KALSHI_Pkg_2", "Comp", None, ""),
    row(7, "271", "RC", "MM", None, "X"),
]


class SplitPackage(unittest.TestCase):
    def test_split(self):
        for text, expected in {
            "Shiver_Pkg_4": ("Shiver", "Pkg_4"),
            "KALSHI BEASTMODE_Pkg_1": ("KALSHI BEASTMODE", "Pkg_1"),
            "TRUCKS_14719_Pkg_10": ("TRUCKS_14719", "Pkg_10"),
            "14903_Brand2pt0_Pkg_1": ("14903_Brand2pt0", "Pkg_1"),
            "Show Package 3": ("Show", "Package 3"),
            "RC": ("RC", ""),
            "Pkg_1": ("Pkg_1", ""),
            None: ("", ""),
        }.items():
            self.assertEqual(a.split_package(text), expected)


class Grouping(unittest.TestCase):
    def setUp(self):
        self.groups = a.group_rows(ROWS)

    def test_one_row_per_client_show_package_in_package_order(self):
        self.assertEqual(
            [(g["client"], g["show"], g["pkg"]) for g in self.groups],
            [("120", "KALSHI", "Pkg_1"), ("120", "KALSHI", "Pkg_2"),
             ("120", "KALSHI", "Pkg_10"), ("271", "RC", "")],
        )

    def test_shots_tasks_and_eta(self):
        first, second = self.groups[0], self.groups[1]
        self.assertEqual(first["totalShots"], 2)  # SH1 (two tasks) + SH2
        self.assertEqual(first["tasks"], "PAINT, ROTO")
        self.assertEqual(first["eta"], "2026-09-05")
        self.assertEqual(second["totalShots"], 2)  # rows without a Shot ID

    def test_summary(self):
        self.assertEqual(
            a.summarize(self.groups),
            {"activeClients": 2, "activeShows": 2, "activeShots": 6},
        )
        self.assertEqual(
            a.summarize([]),
            {"activeClients": 0, "activeShows": 0, "activeShots": 0},
        )

    def test_shows_stay_together_whatever_their_eta(self):
        groups = a.group_rows([
            row(1, "9", "Zed_Pkg_1", eta=date(2026, 1, 1)),
            row(2, "9", "Alpha_Pkg_2", eta=date(2026, 3, 1)),
            row(3, "9", "Alpha_Pkg_1"),
        ])
        self.assertEqual(
            [(g["show"], g["pkg"]) for g in groups],
            [("Alpha", "Pkg_1"), ("Alpha", "Pkg_2"), ("Zed", "Pkg_1")],
        )

    def test_department_table(self):
        groups = a.group_rows([
            row(1, "9", "A_Pkg_1", "Roto, Paint", date(2026, 9, 9), "S1", 2.5),
            row(2, "9", "A_Pkg_2", "roto", date(2026, 9, 5), "S2", 1),
            row(3, "9", "B", "CGI", None, "S3", 4),
        ])
        table = {d["department"]: d for d in a.summarize_departments(groups)}
        self.assertEqual(list(table), ["ROTO", "PAINT", "MM", "COMP", "CGI"])
        self.assertEqual(
            table["ROTO"],
            {"department": "ROTO", "totalShows": 1, "mandays": 3.5, "eta": "2026-09-05"},
        )
        self.assertEqual((table["CGI"]["totalShows"], table["CGI"]["mandays"]), (1, 4))
        self.assertEqual(table["COMP"]["totalShows"], 0)
        self.assertIsNone(table["MM"]["eta"])

    def test_filters(self):
        def names(**f):
            return [g["pkg"] or g["show"] for g in a.filter_groups(self.groups, **f)]

        self.assertEqual(names(search="kalshi_pkg_10"), ["Pkg_10"])
        self.assertEqual(names(client="271"), ["RC"])
        self.assertEqual(names(task="roto"), ["Pkg_1"])
        self.assertEqual(names(client="120", task="comp"), ["Pkg_2"])
        self.assertEqual(names(search="nothing"), [])
        self.assertEqual(len(names()), 4)


if __name__ == "__main__":
    unittest.main()
