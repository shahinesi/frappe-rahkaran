import unittest

from frappe_rahkaran.sync.exit_history import build_exit_history


class TestExitHistory(unittest.TestCase):
    mapping = {
        "employee_id": "id",
        "employee_number": "employeeCode",
        "employee_status": "stateTitle",
        "inactive_date": "inactiveDate",
    }

    def test_historical_exits_do_not_require_employee_or_join_date(self):
        rows = [
            {
                "id": 1,
                "employeeCode": "001",
                "stateTitle": "Inactive",
                "inactiveDate": "2026-06-22T00:00:00",
            },
            {
                "id": 2,
                "employeeCode": "002",
                "stateTitle": "Inactive",
                "inactiveDate": "1405/04/01",
            },
            {"id": 3, "employeeCode": "003", "stateTitle": "Active", "inactiveDate": None},
        ]
        result = build_exit_history(
            rows, self.mapping, {"inactive"}, {"1": {"2026-06-22"}}, "Company"
        )
        self.assertEqual(result["months"], {"2026-06": 2})
        self.assertEqual(result["not_in_employee"], {"2026-06": 1})
        self.assertEqual(result["days"], {"2026-06-22": 2})
        self.assertEqual(result["not_in_employee_days"], {"2026-06-22": 1})

    def test_unique_employee_number_avoids_double_counting(self):
        rows = [
            {"id": 1, "employeeCode": "001", "stateTitle": "Inactive", "inactiveDate": "2026-06-22"}
        ]
        result = build_exit_history(
            rows, self.mapping, {"inactive"}, {}, "Company", {"001": {"2026-06-22"}}
        )
        self.assertEqual(result["not_in_employee"], {})

    def test_duplicate_ids_reject_snapshot(self):
        with self.assertRaises(ValueError):
            build_exit_history([{"id": 1}, {"id": 1}], self.mapping, set(), {}, "Company")

    def test_invalid_dates_are_reported(self):
        result = build_exit_history(
            [{"id": 1, "stateTitle": "Inactive", "inactiveDate": "invalid"}],
            self.mapping,
            {"inactive"},
            {},
            "Company",
        )
        self.assertEqual(result["invalid_dates"], 1)
        self.assertEqual(result["months"], {})

    def test_historical_exits_keep_source_departments(self):
        mapping = {**self.mapping, "department_id": "departmentId", "department_name": "departmentTitle"}
        rows = [
            {"id": 1, "stateTitle": "Inactive", "inactiveDate": "2026-06-22",
             "departmentId": 10, "departmentTitle": "فروش"},
            {"id": 2, "stateTitle": "Inactive", "inactiveDate": "2026-06-22",
             "departmentId": 20, "departmentTitle": "فروش"},
            {"id": 3, "stateTitle": "Inactive", "inactiveDate": "2026-06-22"},
            {"id": 4, "stateTitle": "Inactive", "inactiveDate": "2026-06-22",
             "departmentId": 10, "departmentTitle": "فروش"},
        ]
        result = build_exit_history(rows, mapping, {"inactive"}, {"4": {"2026-06-22"}}, "Company")
        groups = result["not_in_employee_departments"]
        self.assertEqual(sum(r["count"] for r in groups), 3)
        self.assertEqual({r["department_id"] for r in groups}, {"10", "20", ""})
        self.assertEqual(len({r["department_title"] for r in groups}), 3)
