from types import SimpleNamespace
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase

from frappe_rahkaran.sync.service import _sync_employee_rows


class TestEmployeeSynchronization(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = frappe.get_all("Company", pluck="name", limit=1)[0]
        cls.gender = (
            "Male"
            if frappe.db.exists("Gender", "Male")
            else frappe.get_all("Gender", pluck="name", limit=1)[0]
        )

    def setUp(self):
        self.employee_id = f"0{uuid4().int % 1_000_000_000:09d}"
        self.settings = SimpleNamespace(
            default_company=self.company,
            deactivate_missing_employees=0,
            email_domain="example.test",
        )
        self.mapping = {
            "employee_id": "NationalID",
            "first_name": "GivenName",
            "gender": "Gender",
            "date_of_birth": "BirthDate",
            "date_of_joining": "JoinDate",
        }
        self.row = {
            "NationalID": self.employee_id,
            "GivenName": "Rahkaran Sync Test",
            "Gender": self.gender,
            "BirthDate": "1990-01-01",
            "JoinDate": "2020-01-01",
        }

    def test_dry_run_and_repeated_sync_are_idempotent_and_keep_leading_zero(self):
        preview = _sync_employee_rows(self.settings, [self.row], self.mapping, True)
        self.assertEqual(preview, {"created": 1, "updated": 0, "skipped": 0})
        self.assertFalse(
            frappe.db.exists("Employee", {"custom_rahkaran_employee_id": self.employee_id})
        )
        first = _sync_employee_rows(self.settings, [self.row], self.mapping, False)
        second = _sync_employee_rows(self.settings, [self.row], self.mapping, False)
        self.assertEqual(first["created"], 1)
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["updated"], 1)
        self.assertEqual(
            frappe.db.count("Employee", {"custom_rahkaran_employee_id": self.employee_id}), 1
        )
        self.assertTrue(frappe.db.exists("User", {"username": self.employee_id}))

    def test_duplicate_ids_are_skipped_instead_of_creating_duplicate_records(self):
        result = _sync_employee_rows(self.settings, [self.row, self.row], self.mapping, True)
        self.assertEqual(result, {"created": 1, "updated": 0, "skipped": 1})
