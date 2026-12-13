import json
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase

from frappe_rahkaran.sync.service import (
    _deactivate_missing,
    _sync_employees,
)


class TestRahkaranEmployeeSync(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = (
            frappe.db.get_value("Company", "شهرفرش", "name")
            or frappe.get_all("Company", pluck="name", limit=1)[0]
        )

    def setUp(self):
        super().setUp()
        self.settings = frappe.get_single("Rahkaran Settings")
        self.settings.default_company = self.company
        self.settings.email_domain = "example.test"
        self.settings.active_status_values = json.dumps(["فعال"])
        self.settings.inactive_status_values = json.dumps(["غیرفعال"])
        self.settings.full_snapshot_verified = 0
        self.settings.approved_snapshot_row_count = 0
        self.settings.smtp_verified = 0
        self.settings.send_welcome_email = 0
        self.gender = (
            "Male"
            if frappe.db.exists("Gender", "Male")
            else frappe.get_all("Gender", pluck="name", limit=1)[0]
        )
        self.external_id = f"RAH-{uuid4().hex}"
        self.national_id = f"{uuid4().int % 10**10:010d}"
        self.section = {
            "title": "Verified test section",
            "columns": [
                {"name": name, "label": name}
                for name in (
                    "id",
                    "nationalId",
                    "fullName",
                    "statusTitle",
                    "hireDate",
                    "dateOfBirth",
                    "gender",
                )
            ],
            "rows": [
                {
                    "id": self.external_id,
                    "nationalId": self.national_id,
                    "fullName": "کارمند آزمایشی چندبخشی",
                    "statusTitle": "فعال",
                    "hireDate": "2020-03-15",
                    "dateOfBirth": "1990-01-01",
                    "gender": self.gender,
                }
            ],
        }
        self.settings.employee_field_mapping = json.dumps(
            {
                "employee_id": "id",
                "national_id": "nationalId",
                "full_name": "fullName",
                "employee_status": "statusTitle",
                "date_of_joining": "hireDate",
                "date_of_birth": "dateOfBirth",
                "gender": "gender",
            }
        )

    def test_create_is_idempotent_and_preserves_national_id_as_text(self):
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with patch("frappe_rahkaran.sync.service._read_section", return_value=self.section):
            first, _, _ = _sync_employees(self.settings, self.section, organization, False)
            second, _, _ = _sync_employees(self.settings, self.section, organization, False)

        employee_name = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        user_name = frappe.db.get_value("User", {"username": self.national_id}, "name")
        self.assertTrue(employee_name)
        self.assertTrue(user_name)
        self.assertEqual(
            frappe.db.count("Employee", {"custom_rahkaran_employee_id": self.external_id}), 1
        )
        self.assertEqual(
            frappe.db.get_value("User", user_name, "email"), f"{self.national_id}@example.test"
        )
        self.assertEqual(frappe.db.get_value("Employee", employee_name, "user_id"), user_name)
        self.assertEqual(frappe.db.get_value("User", user_name, "enabled"), 0)
        self.assertEqual(frappe.db.get_value("User", user_name, "custom_rahkaran_managed"), 1)
        self.assertEqual(first["employees_created"], 1)
        self.assertEqual(second["employees_updated"], 1)
        self.assertEqual(first["users_pending_activation"], 1)
        self.assertEqual(second["users_pending_activation"], 1)
        self.assertEqual(second["users_updated"], 0)

    def test_dry_run_does_not_create_employee_or_user(self):
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with patch("frappe_rahkaran.sync.service._read_section", return_value=self.section):
            result, _, _ = _sync_employees(self.settings, self.section, organization, True)
        self.assertEqual(result["employees_created"], 1)
        self.assertEqual(result["users_created"], 1)
        self.assertFalse(
            frappe.db.exists("Employee", {"custom_rahkaran_employee_id": self.external_id})
        )
        self.assertFalse(frappe.db.exists("User", {"username": self.national_id}))

    def test_new_employee_without_verified_hire_date_is_skipped(self):
        self.settings.employee_field_mapping = json.dumps(
            {
                "employee_id": "id",
                "national_id": "nationalId",
                "full_name": "fullName",
                "employee_status": "statusTitle",
            }
        )
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with patch("frappe_rahkaran.sync.service._read_section", return_value=self.section):
            result, _, _ = _sync_employees(self.settings, self.section, organization, False)
        self.assertEqual(result["employees_created"], 0)
        self.assertEqual(result["users_created"], 0)
        self.assertFalse(
            frappe.db.exists("Employee", {"custom_rahkaran_employee_id": self.external_id})
        )
        self.assertFalse(frappe.db.exists("User", {"username": self.national_id}))
        self.assertFalse(result["snapshot_safe"])

    def test_unmapped_status_blocks_updates_and_snapshot_deactivation(self):
        self.section["rows"][0]["statusTitle"] = "وضعیت ناشناخته"
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with patch("frappe_rahkaran.sync.service._read_section", return_value=self.section):
            result, _, snapshot_ids = _sync_employees(
                self.settings, self.section, organization, False
            )
        self.settings.full_snapshot_verified = 1
        self.settings.approved_snapshot_row_count = 0
        self.assertEqual(result["employees_created"], 0)
        self.assertFalse(result["snapshot_safe"])
        self.assertEqual(_deactivate_missing(self.settings, 1, snapshot_ids, result, False), 0)

    def test_snapshot_deactivation_requires_explicit_approval_and_complete_rows(self):
        counts = {"snapshot_safe": True, "records_skipped": 0, "warnings": set()}
        self.settings.full_snapshot_verified = 1
        self.settings.approved_snapshot_row_count = 2
        self.assertEqual(_deactivate_missing(self.settings, 1, set(), counts, False), 0)
        self.assertIn(
            "Bulk deactivation skipped: full Snapshot, valid rows "
            "and exact count were not approved",
            counts["warnings"],
        )
