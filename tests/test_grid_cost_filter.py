"""Client Approved Cost / Currency filters. Run: python -m unittest"""

import json
import unittest
from decimal import Decimal

from production import grid_filters as gf


def row(cost, currency="USD", status="WIP"):
    return {"clientApprovedCost": cost, "currency": currency, "status": status}


def matches(r, **payload):
    return gf.row_matches(r, gf.parse_filters(json.dumps(payload)))


class ParseCost(unittest.TestCase):
    def test_amounts(self):
        for text, expected in [
            ("1200", "1200"),
            (" 1,200.50 ", "1200.50"),
            ("1,25,000", "125000"),
            ("$1,200", "1200"),
            ("₹ 500", "500"),
            ("USD 1200", "1200"),
            ("1200 euro", "1200"),
            ("1200/-", "1200"),
            ("Rs. 750", "750"),
            ("0", "0"),
        ]:
            self.assertEqual(gf.parse_cost(text), Decimal(expected), text)

    def test_the_rows_own_currency_name_is_accepted(self):
        self.assertEqual(gf.parse_cost("AED 90", "AED"), Decimal(90))
        self.assertIsNone(gf.parse_cost("AED 90", "USD"))

    def test_not_an_amount(self):
        for text in [
            None, "", "  ", "TBC", "-", "12k", "1200-1500", "1200 1500",
            "10 per frame", "1.200,50", "1,5", "v2", "NaN", "Infinity",
        ]:
            self.assertIsNone(gf.parse_cost(text), text)


class CostFilter(unittest.TestCase):
    def test_minimum_maximum_and_range_are_inclusive(self):
        self.assertTrue(matches(row("100"), cost={"min": 100, "currency": "USD"}))
        self.assertFalse(matches(row("99.99"), cost={"min": 100, "currency": "USD"}))
        self.assertTrue(matches(row("500"), cost={"max": "500", "currency": "USD"}))
        self.assertFalse(matches(row("501"), cost={"max": "500", "currency": "USD"}))
        between = {"min": "100", "max": "1,000", "currency": "USD"}
        self.assertTrue(matches(row("$1,000"), cost=between))
        self.assertFalse(matches(row("9"), cost=between))  # not text order

    def test_blank_and_unreadable_costs_never_match(self):
        for value in (None, "", "TBC"):
            self.assertFalse(matches(row(value), cost={"min": 0, "currency": "USD"}))

    def test_other_currencies_are_never_compared(self):
        cost = {"min": 100, "currency": "usd"}
        self.assertTrue(matches(row("150", "USD"), cost=cost))
        self.assertFalse(matches(row("15000", "INR"), cost=cost))
        self.assertFalse(matches(row("150", None), cost=cost))
        self.assertTrue(matches(row("150", None), cost={"min": 100, "currency": "Blank"}))

    def test_combines_with_other_filters(self):
        cost = {"min": 100, "currency": "USD"}
        self.assertTrue(matches(row("150"), cost=cost, chips={"status": ["WIP"]}))
        self.assertFalse(matches(row("150"), cost=cost, chips={"status": ["HOLD"]}))

    def test_currency_chip_is_exact(self):
        self.assertFalse(matches(row("1", "AUSD"), chips={"currency": ["USD"]}))
        self.assertTrue(matches(row("1", "usd"), chips={"currency": ["USD", "INR"]}))
        self.assertTrue(matches(row("1", None), chips={"currency": ["Blank"]}))

    def test_invalid_filters_are_rejected(self):
        for cost in (
            {"min": 1},
            {"min": "abc", "currency": "USD"},
            {"min": "NaN", "currency": "USD"},
            {"min": 5, "max": 1, "currency": "USD"},
            [1, 2],
        ):
            with self.assertRaises(ValueError):
                gf.parse_filters(json.dumps({"cost": cost}))

    def test_no_bound_means_no_filter(self):
        for raw in (None, "{}", json.dumps({"cost": {"min": "", "currency": "USD"}})):
            self.assertFalse(gf.has_active_filters(gf.parse_filters(raw)))
        active = gf.parse_filters(json.dumps({"cost": {"min": 0, "currency": "USD"}}))
        self.assertTrue(gf.has_active_filters(active))


if __name__ == "__main__":
    unittest.main()
