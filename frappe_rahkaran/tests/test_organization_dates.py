"""Synthetic unit tests for Rahkaran date and organization parsing."""

import unittest

from frappe_rahkaran.sync.dates import parse_report_date
from frappe_rahkaran.sync.organization import (
    OrganizationStructureError,
    build_organization_graph,
    match_employee_report_to_org,
    stale_employee_link_nodes,
)


class TestRahkaranReportDates(unittest.TestCase):
    def test_jalali_conversion(self):
        self.assertEqual(parse_report_date("1394/06/31"), "2015-09-22")

    def test_jalali_leap_day(self):
        self.assertEqual(parse_report_date("1399/12/30"), "2021-03-20")

    def test_jalali_leap_boundary(self):
        self.assertEqual(parse_report_date("1395/12/30"), "2017-03-20")
        with self.assertRaisesRegex(ValueError, "Invalid Jalali"):
            parse_report_date("1394/12/30")

    def test_invalid_jalali_day_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Invalid Jalali"):
            parse_report_date("1400/12/30")

    def test_invalid_jalali_month_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Invalid Jalali"):
            parse_report_date("1399/13/01")

    def test_blank_and_gregorian_dates(self):
        self.assertIsNone(parse_report_date(""))
        self.assertEqual(parse_report_date("2015-09-22"), "2015-09-22")


class TestRahkaranOrganizationGraph(unittest.TestCase):
    def test_preserves_nodes_empty_posts_and_multiple_occupants(self):
        rows = [
            {"NodeKey": "unit", "ParentKey": "", "NodeType": "source-unit"},
            {"NodeKey": "post", "ParentKey": "unit", "NodeType": "source-post"},
            {"NodeKey": "person-a", "ParentKey": "post", "NodeType": "source-occupant"},
            {"NodeKey": "person-b", "ParentKey": "post", "NodeType": "source-occupant"},
            {"NodeKey": "vacant-post", "ParentKey": "unit", "NodeType": "source-post"},
        ]
        graph = build_organization_graph(rows)
        self.assertEqual(graph["node_count"], 5)
        self.assertEqual(graph["children"]["post"], ["person-a", "person-b"])
        self.assertEqual(graph["nodes"]["vacant-post"]["NodeType"], "source-post")
        self.assertEqual(graph["roots"], ["unit"])

    def test_reports_missing_parent_without_losing_node(self):
        graph = build_organization_graph(
            [{"NodeKey": "unit", "ParentKey": "missing", "NodeType": "raw"}]
        )
        self.assertEqual(graph["missing_parents"], ["missing"])
        self.assertIn("unit", graph["nodes"])

    def test_duplicate_node_key_is_rejected(self):
        rows = [
            {"NodeKey": "duplicate", "ParentKey": "", "NodeType": "a"},
            {"NodeKey": "duplicate", "ParentKey": "", "NodeType": "b"},
        ]
        with self.assertRaisesRegex(OrganizationStructureError, "Duplicate NodeKey"):
            build_organization_graph(rows)

    def test_cycle_is_rejected(self):
        rows = [
            {"NodeKey": "a", "ParentKey": "b", "NodeType": "raw"},
            {"NodeKey": "b", "ParentKey": "a", "NodeType": "raw"},
        ]
        with self.assertRaisesRegex(OrganizationStructureError, "cycle"):
            build_organization_graph(rows)

    def test_only_exact_string_employee_code_pair_is_joined(self):
        result = match_employee_report_to_org(
            [{"employeeCode": "00123"}, {"employeeCode": 123}],
            [
                {"EmployeeCode": "00123", "EmploymentDate": "1394/06/31"},
                {"employeeCode": "00123", "EmployeeName": "irrelevant"},
            ],
        )
        self.assertEqual(
            result["matches"],
            {"00123": [{"EmployeeCode": "00123", "EmploymentDate": "1394/06/31"}]},
        )
        self.assertEqual(result["ambiguous_codes"], set())

    def test_absent_employee_links_require_explicit_nonempty_complete_snapshot(self):
        existing = [("current", "EMP-1"), ("stale-linked", "EMP-2"), ("stale-empty", None)]
        self.assertEqual(stale_employee_link_nodes(existing, ["current"]), [])
        self.assertEqual(
            stale_employee_link_nodes(existing, ["current"], complete_snapshot=True),
            ["stale-linked"],
        )
        self.assertEqual(
            stale_employee_link_nodes(existing, [], complete_snapshot=True),
            [],
        )


if __name__ == "__main__":
    unittest.main()
