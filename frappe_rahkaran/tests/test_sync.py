from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase

from frappe_rahkaran.sync.connector import _assert_source_view, validate_identifier
from frappe_rahkaran.sync.service import _mapped_values, _sync_rows, run_sync


class TestRahkaranSync(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		cls.company = frappe.get_all("Company", pluck="name", limit=1)[0]
		cls.gender = "Male" if frappe.db.exists("Gender", "Male") else frappe.get_all("Gender", pluck="name", limit=1)[0]

	def setUp(self):
		self.external_id = "RT-" + uuid4().hex
		self.mapping = {
			"employee_id": "PersonnelCode",
			"employee_name": "FullName",
			"gender": "Gender",
			"date_of_birth": "BirthDate",
			"date_of_joining": "JoinDate",
		}
		self.row = {
			"PersonnelCode": self.external_id,
			"FullName": "Rahkaran Test Person",
			"Gender": self.gender,
			"BirthDate": "1990-01-01",
			"JoinDate": "2020-01-01",
		}
		self.settings = frappe.get_single("Rahkaran Settings")
		self.settings.default_company = self.company
		self.settings.create_missing_employees = 1

	def test_dry_run_does_not_create_employee_then_sync_is_idempotent(self):
		preview = _sync_rows(self.settings, self.mapping, [self.row], dry_run=True)
		self.assertEqual(preview, {"created": 1, "updated": 0, "skipped": 0, "warnings": []})
		self.assertFalse(frappe.db.exists("Employee", {"custom_rahkaran_employee_id": self.external_id}))

		first = _sync_rows(self.settings, self.mapping, [self.row], dry_run=False)
		second = _sync_rows(self.settings, self.mapping, [self.row], dry_run=False)
		self.assertEqual(first["created"], 1)
		self.assertEqual(second["created"], 0)
		self.assertEqual(second["updated"], 1)
		self.assertEqual(frappe.db.count("Employee", {"custom_rahkaran_employee_id": self.external_id}), 1)

	def test_duplicate_source_identifiers_are_processed_once(self):
		result = _sync_rows(self.settings, self.mapping, [self.row, self.row], dry_run=True)
		self.assertEqual(result, {"created": 1, "updated": 0, "skipped": 1, "warnings": ["Duplicate source Employee ID was skipped"]})

	def test_unresolved_source_email_does_not_unlink_existing_user(self):
		user_email = f"existing-{uuid4().hex}@example.test"
		user = frappe.get_doc(
			{"doctype": "User", "email": user_email, "first_name": "Existing", "user_type": "System User"}
		).insert(ignore_permissions=True)
		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "Existing",
				"company": self.company,
				"gender": self.gender,
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"user_id": user.name,
				"custom_rahkaran_employee_id": self.external_id,
			}
		).insert(ignore_permissions=True)
		mapping = {**self.mapping, "email": "WorkEmail"}
		row = {**self.row, "WorkEmail": "not-yet-provisioned@example.test"}
		_sync_rows(self.settings, mapping, [row], dry_run=False)
		self.assertEqual(frappe.db.get_value("Employee", employee.name, "user_id"), user.name)

	def test_source_manager_cycle_stops_sync(self):
		mapping = {**self.mapping, "manager_id": "ManagerCode"}
		first = {**self.row, "ManagerCode": "RT-SECOND"}
		second = {**self.row, "PersonnelCode": "RT-SECOND", "ManagerCode": self.external_id}
		with self.assertRaises(frappe.ValidationError):
			_sync_rows(self.settings, mapping, [first, second], dry_run=True)

	def test_value_mapping_normalizes_source_codes_and_identifiers_are_validated(self):
		mapped = _mapped_values(
			{"Gender": "F", "PersonnelCode": self.external_id, "FullName": "Person"},
			{"gender": "Gender", "employee_id": "PersonnelCode", "employee_name": "FullName"},
			{"gender": {"F": "Female"}},
			self.company,
		)
		self.assertEqual(mapped["gender"], "Female")
		self.assertEqual(validate_identifier("dbo", "schema"), "dbo")
		with self.assertRaises(frappe.ValidationError):
			validate_identifier("dbo; DROP TABLE Employee", "schema")

	def test_source_object_must_be_a_view(self):
		class Cursor:
			def execute(self, query, schema, view):
				self.query = query
				self.parameters = (schema, view)

			def fetchone(self):
				return None

		cursor = Cursor()
		with self.assertRaises(frappe.ValidationError):
			_assert_source_view(cursor, "dbo", "EmployeeTable")
		self.assertIn("s.name = ?", cursor.query)
		self.assertEqual(cursor.parameters, ("dbo", "EmployeeTable"))

	def test_disconnect_is_logged_and_secret_is_redacted(self):
		with (
			patch("frappe_rahkaran.sync.service.fetch_employee_rows", side_effect=RuntimeError("network secret-token")),
			patch("frappe_rahkaran.sync.service.frappe_rahkaran_password", return_value="secret-token"),
		):
			result = run_sync(dry_run=True)
		self.assertFalse(result["ok"])
		self.assertNotIn("secret-token", result["error"])
		self.assertEqual(frappe.db.get_value("Rahkaran Sync Log", result["log"], "status"), "Failed")

__all__ = ["TestIssuePermissions", "TestRahkaranSync"]
