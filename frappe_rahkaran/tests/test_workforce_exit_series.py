import unittest

from frappe_rahkaran.reporting.workforce_localization import positive_exit_series


class TestWorkforceExitSeries(unittest.TestCase):
    def test_exit_counts_are_positive_and_other_series_unchanged(self):
        config = {
            "y_axis": {
                "series": [
                    {"measure": {"expression": {"type": "expression", "expression": "sum(joined)"}}},
                    {"measure": {"expression": {"type": "expression", "expression": "0 - sum(left)"}}},
                    {"measure": {"expression": {"type": "expression", "expression": "sum(employed)"}}},
                ]
            }
        }
        self.assertTrue(positive_exit_series(config))
        expressions = [s["measure"]["expression"]["expression"] for s in config["y_axis"]["series"]]
        self.assertEqual(expressions, ["sum(joined)", "sum(left)", "sum(employed)"])
        self.assertFalse(positive_exit_series(config))

    def test_custom_expressions_are_preserved(self):
        config = {"y_axis": {"series": [{"measure": {"expression": {"expression": "-sum(other)"}}}]}}
        self.assertFalse(positive_exit_series(config))
        self.assertFalse(positive_exit_series({}))
