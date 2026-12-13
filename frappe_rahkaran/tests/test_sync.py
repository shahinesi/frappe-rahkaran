import json
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase

from frappe_rahkaran.organization import EMPLOYEE_ISSUE_ROLE, ensure_employee_issue_role
from frappe_rahkaran.sync.service import (
    _employee_status,
    _mapping,
    _normalized_id,
    _settings_list,
    _sync_employees,
)


class TestRahkaranSyncMapping(FrappeTestCase):
    def test_external_ids_preserve_leading_zeroes(self):
        self.assertEqual(_normalized_id("0018436651"), "0018436651")
        self.assertEqual(_normalized_id(18436651), "18436651")

    def test_status_is_never_guessed(self):
        active = {"فعال"}
        inactive = {"غیرفعال"}
        self.assertEqual(_employee_status("فعال", active, inactive), "Active")
        self.assertEqual(_employee_status("غیرفعال", active, inactive), "Inactive")
        self.assertIsNone(_employee_status("تعلیق", active, inactive))
        self.assertIsNone(_employee_status(None, active, inactive))

    def test_settings_values_are_explicit_json(self):
        self.assertEqual(_settings_list('["فعال", "Active"]', "statuses"), {"فعال", "active"})
        with self.assertRaises(frappe.ValidationError):
            _settings_list('"فعال"', "statuses")

    def test_mapping_requires_columns_confirmed_by_report(self):
        columns = [{"name": "externalKey", "label": "External Key"}]
        settings = frappe._dict(employee_field_mapping='{"employee_id":"externalKey"}')
        self.assertEqual(
            _mapping(settings, "employee", {"employee_id"}, columns, ("employee_id",)),
            {"employee_id": "externalKey"},
        )
        with self.assertRaises(frappe.ValidationError):
            _mapping(settings, "employee", {"employee_id"}, [{"name": "other"}], ("employee_id",))

    def test_synced_employee_link_assigns_minimal_role_not_support_role(self):
        ensure_employee_issue_role()
        company = frappe.get_all("Company", pluck="name", limit=1)[0]
        national_id = str(uuid4().int % 10_000_000_000).zfill(10)
        source_row = {
            "externalId": f"test-{uuid4().hex}",
            "nationalId": national_id,
            "fullName": "Rahkaran Sync Test",
            "hireDate": "2020-01-01",
            "employeeStatus": "active",
        }
        columns = [{"name": key, "label": key} for key in source_row]
        settings = frappe._dict(
            employee_report_path="/DataSources/test",
            employee_report_title="Employees",
            employee_field_mapping=json.dumps(
                {
                    "employee_id": "externalId",
                    "national_id": "nationalId",
                    "full_name": "fullName",
                    "date_of_joining": "hireDate",
                    "status": "employeeStatus",
                }
            ),
            max_rows=100,
            active_status_values='["active"]',
            inactive_status_values='["inactive"]',
            default_company=company,
            email_domain="example.invalid",
            smtp_verified=0,
            send_welcome_email=0,
            full_snapshot_verified=0,
            approved_snapshot_row_count=None,
        )
        with patch(
            "frappe_rahkaran.sync.service.read_report",
            return_value=[{"title": "Employees", "columns": columns, "rows": [source_row]}],
        ):
            result, _ = _sync_employees(settings, dry_run=False)
        employee_name = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": source_row["externalId"]}, "name"
        )
        employee = frappe.get_doc("Employee", employee_name)
        self.assertEqual(result["employees_created"], 1)
        self.assertEqual(employee.user_id, f"{national_id}@example.invalid")
        roles = set(frappe.get_roles(employee.user_id))
        self.assertIn(EMPLOYEE_ISSUE_ROLE, roles)
        self.assertNotIn("Support Team", roles)
