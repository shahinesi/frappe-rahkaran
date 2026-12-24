import json
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase

from frappe_rahkaran.sync.service import (
    USER_DISABLED_BY_SYNC_FIELD,
    _deactivate_missing,
    _employee_values,
    _organization_snapshot_is_complete,
    _read_section,
    _status,
    _sync_employees,
    _sync_organization,
    _sync_outcome_status,
    _upsert_user,
    run_sync,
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
        self.settings.inactive_status_values = json.dumps(["غیرفعال", "غیر فعال"])
        self.settings.full_snapshot_verified = 0
        self.settings.approved_snapshot_row_count = 0
        self.settings.smtp_verified = 0
        self.settings.send_welcome_email = 0
        self.settings.employee_report_status = "Verified"
        self.settings.organization_report_status = "Verified"
        self.gender = (
            "Male"
            if frappe.db.exists("Gender", "Male")
            else frappe.get_all("Gender", pluck="name", limit=1)[0]
        )
        self.external_id = f"RAH-{uuid4().hex}"
        self.national_id = f"{uuid4().int % 10**10:010d}"
        self.mobile = f"09{uuid4().int % 10**9:09d}"
        self.mobile_next = f"09{uuid4().int % 10**9:09d}"
        self.mobile_third = f"09{uuid4().int % 10**9:09d}"
        self.section = {
            "title": "Verified test section",
            "columns": [
                {"name": name, "label": name}
                for name in (
                    "id",
                    "employeeCode",
                    "nationalId",
                    "mobile",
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
                    "employeeCode": f"E-{uuid4().hex[:8]}",
                    "nationalId": self.national_id,
                    "mobile": self.mobile,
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
                "employee_number": "employeeCode",
                "national_id": "nationalId",
                "mobile_no": "mobile",
                "full_name": "fullName",
                "employee_status": "statusTitle",
                "date_of_joining": "hireDate",
                "date_of_birth": "dateOfBirth",
                "gender": "gender",
            }
        )

    def test_new_hire_status_is_active_when_configured_by_verified_profile(self):
        self.assertEqual(_status("جدید", {"فعال", "جدید"}, {"غیر فعال"}), "Active")
        self.assertEqual(_status("غیر فعال", {"فعال", "جدید"}, {"غیر فعال"}), "Inactive")
        self.assertIsNone(_status("مرخصی پزشکی", {"فعال", "جدید"}, {"غیر فعال"}))

    def _run_sync_with_employee_counts(
        self, dry_run, employee_error=None, employee_counts=None, records_read=10
    ):
        lock = Mock()
        lock.acquire.return_value = True
        cache = frappe.cache()
        organization = {
            "departments_created": 0,
            "departments_updated": 0,
            "designations_created": 0,
            "designations_updated": 0,
            "organization_skipped": 0,
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
            "warnings": [],
        }
        employee_counts = employee_counts or {
            "employees_created": 2,
            "employees_updated": 3,
            "employees_unchanged": 0,
            "users_created": 1,
            "users_updated": 4,
            "users_unchanged": 0,
            "users_pending_activation": 0,
            "records_skipped": 0,
            "warnings": set(),
            "item_errors": [],
            "snapshot_safe": True,
        }
        with (
            patch.object(cache, "lock", return_value=lock),
            patch("frappe_rahkaran.sync.service.frappe.get_single", return_value=self.settings),
            patch("frappe_rahkaran.sync.service._sync_organization", return_value=organization),
            patch("frappe_rahkaran.sync.service._read_section", return_value=self.section),
            patch(
                "frappe_rahkaran.sync.service._sync_employees",
                side_effect=employee_error,
                return_value=(employee_counts, records_read, set()),
            ),
            patch("frappe_rahkaran.sync.service._deactivate_missing", return_value=0),
        ):
            return run_sync(dry_run=dry_run)

    def test_organization_job_title_is_authoritative_over_employee_report_title(self):
        values = {
            "employee_number": "E-123",
            "full_name": "Test Employee",
            "designation_name": "Stale Employee Report Title",
        }
        organization = {
            "designation_employee_codes": {"E-123"},
            "employee_designations_by_code": {"E-123": "Verified Organization Designation"},
        }
        # A stale or ambiguous employee-report title must not be validated
        # before the authoritative organization title is selected.
        with patch(
            "frappe_rahkaran.sync.service.frappe.get_all",
            side_effect=AssertionError("stale designation lookup must be skipped"),
        ):
            result = _employee_values(
                values, self.settings, "Active", organization=organization
            )
        self.assertEqual(result["designation"], "Verified Organization Designation")

    def test_expanded_employee_report_title_is_discovered_from_unique_live_schema(self):
        self.settings.employee_report_path = "/DataSources/009_EmployeeStatusList"
        self.settings.employee_report_title = "ActiveEmployees"
        section = {
            "title": "EmployeeStatusList",
            "columns": [
                {"name": name, "label": name}
                for name in ("id", "fullName", "stateTitle")
            ],
            "rows": [],
        }
        with patch("frappe_rahkaran.sync.service.read_report", return_value=[section]):
            selected = _read_section(self.settings, "employee")
        self.assertEqual(selected["title"], "EmployeeStatusList")
        self.assertEqual(self.settings.employee_report_title, "EmployeeStatusList")

    def test_inactive_employee_sync_saves_real_jalali_exit_date_and_disables_user(self):
        section = json.loads(json.dumps(self.section))
        section["columns"].extend(
            [
                {"name": "stateTitle", "label": "stateTitle"},
                {"name": "inactiveDatePersian", "label": "inactiveDatePersian"},
            ]
        )
        section["rows"][0].update(
            {"stateTitle": "غیر فعال", "inactiveDatePersian": "1405/01/01"}
        )
        mapping = json.loads(self.settings.employee_field_mapping)
        mapping["employee_status"] = "stateTitle"
        mapping["inactive_date"] = "inactiveDatePersian"
        self.settings.employee_field_mapping = json.dumps(mapping, ensure_ascii=False)
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }

        result, _, _ = _sync_employees(self.settings, section, organization, False)

        employee_name = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        user_name = frappe.db.get_value("User", {"username": self.national_id}, "name")
        self.assertTrue(employee_name)
        self.assertTrue(user_name)
        self.assertEqual(frappe.db.get_value("Employee", employee_name, "status"), "Inactive")
        self.assertEqual(
            str(frappe.db.get_value("Employee", employee_name, "relieving_date")),
            "2026-03-21",
        )
        self.assertEqual(frappe.db.get_value("User", user_name, "enabled"), 0)
        self.assertEqual(result["users_inactive"], 1)

    def test_invalid_exit_date_is_reported_without_aborting_employee_sync(self):
        section = json.loads(json.dumps(self.section))
        section["columns"].extend(
            [
                {"name": "stateTitle", "label": "stateTitle"},
                {"name": "inactiveDatePersian", "label": "inactiveDatePersian"},
            ]
        )
        section["rows"][0].update(
            {"stateTitle": "غیر فعال", "inactiveDatePersian": "1405/12/30"}
        )
        mapping = json.loads(self.settings.employee_field_mapping)
        mapping["employee_status"] = "stateTitle"
        mapping["inactive_date"] = "inactiveDatePersian"
        self.settings.employee_field_mapping = json.dumps(mapping, ensure_ascii=False)
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }

        result, _, _ = _sync_employees(self.settings, section, organization, False)

        employee_name = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        self.assertTrue(employee_name)
        self.assertEqual(frappe.db.get_value("Employee", employee_name, "status"), "Inactive")
        self.assertFalse(frappe.db.get_value("Employee", employee_name, "relieving_date"))
        self.assertTrue(any(error["field"] == "inactive_date" for error in result["item_errors"]))

    def test_ambiguous_organization_job_title_does_not_fall_back_to_employee_report(self):
        values = {
            "employee_number": "E-123",
            "full_name": "Test Employee",
            "designation_name": "Unverified Employee Report Title",
        }
        organization = {
            "designation_employee_codes": {"E-123"},
            "employee_designations_by_code": {},
        }
        original_get_all = frappe.get_all

        def reject_employee_report_title_lookup(doctype, *args, **kwargs):
            if doctype == "Designation" and kwargs.get("filters") == {
                "designation_name": "Unverified Employee Report Title"
            }:
                raise AssertionError("the stale Employee Report title must not be queried")
            return original_get_all(doctype, *args, **kwargs)

        with patch(
            "frappe_rahkaran.sync.service.frappe.get_all",
            side_effect=reject_employee_report_title_lookup,
        ):
            result = _employee_values(
                values, self.settings, "Active", organization=organization
            )
        self.assertNotIn("designation", result)

    def test_unmatched_employee_report_designation_issue_does_not_block_other_values(self):
        values = {
            "employee_number": "E-124",
            "full_name": "Test Employee",
            "designation_id": "UNSYNCED-JOB",
            "designation_name": "Ambiguous Employee Report Title",
        }
        issues = []
        original_get_all = frappe.get_all

        def find_designations(doctype, *args, **kwargs):
            if doctype == "Designation" and kwargs.get("filters") == {
                "designation_name": "Ambiguous Employee Report Title"
            }:
                return ["Designation A", "Designation B"]
            return original_get_all(doctype, *args, **kwargs)

        with patch(
            "frappe_rahkaran.sync.service.frappe.get_all", side_effect=find_designations
        ):
            result = _employee_values(
                values,
                self.settings,
                "Active",
                organization={"designation_employee_codes": set()},
                designation_issues=issues,
            )

        self.assertEqual(result["first_name"], "Test Employee")
        self.assertEqual(result["employee_number"], "E-124")
        self.assertNotIn("designation", result)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["source_value"], "Ambiguous Employee Report Title")

    def test_ambiguous_employee_report_designation_does_not_block_employee_or_user_sync(self):
        section = json.loads(json.dumps(self.section))
        section["columns"].extend(
            [
                {"name": "designationId", "label": "Designation ID"},
                {"name": "designationName", "label": "Designation"},
            ]
        )
        section["rows"][0]["designationId"] = "UNSYNCED-JOB"
        section["rows"][0]["designationName"] = "Ambiguous Employee Report Title"
        mapping = json.loads(self.settings.employee_field_mapping)
        mapping["designation_id"] = "designationId"
        mapping["designation_name"] = "designationName"
        self.settings.employee_field_mapping = json.dumps(mapping)
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
            "designation_employee_codes": set(),
        }
        original_get_all = frappe.get_all

        def find_designations(doctype, *args, **kwargs):
            if doctype == "Designation" and kwargs.get("filters") == {
                "designation_name": "Ambiguous Employee Report Title"
            }:
                return ["Designation A", "Designation B"]
            return original_get_all(doctype, *args, **kwargs)

        with patch(
            "frappe_rahkaran.sync.service.frappe.get_all", side_effect=find_designations
        ):
            result, _, _ = _sync_employees(self.settings, section, organization, False)

        employee_name = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        user_name = frappe.db.get_value("User", {"username": self.national_id}, "name")
        self.assertTrue(employee_name)
        self.assertEqual(frappe.db.get_value("Employee", employee_name, "user_id"), user_name)
        self.assertEqual(frappe.db.get_value("User", user_name, "enabled"), 1)
        self.assertEqual(result["employees_created"], 1)
        self.assertEqual(result["users_created"], 1)
        issue = next(item for item in result["item_errors"] if item["field"] == "designation")
        self.assertEqual(issue["stage"], "Designation Mapping")
        self.assertEqual(issue["severity"], "Warning")
        self.assertEqual(issue["result"], "Partial")

    def test_run_sync_logs_dry_run_and_separate_employee_user_counts(self):
        result = self._run_sync_with_employee_counts(dry_run=True)
        log = frappe.get_doc("Rahkaran Sync Log", result["log"])

        self.assertTrue(result["ok"])
        self.assertEqual(log.status, "Dry Run")
        self.assertEqual(log.dry_run, 1)
        self.assertEqual(log.records_created, 3)
        self.assertEqual(log.employees_created, 2)
        self.assertEqual(log.users_created, 1)
        self.assertEqual(log.records_updated, 7)
        self.assertEqual(log.employees_updated, 3)
        self.assertEqual(log.users_updated, 4)
        self.assertEqual(len(log.item_errors), 0)
        self.assertFalse(frappe.has_permission("Rahkaran Sync Log", "read", user="Guest"))
        self.assertFalse(frappe.has_permission("Rahkaran Sync Log Detail", "read", user="Guest"))

    def test_run_sync_marks_all_rejected_employee_rows_failed(self):
        counts = {
            "employees_created": 0,
            "employees_updated": 0,
            "employees_unchanged": 0,
            "users_created": 0,
            "users_updated": 0,
            "users_unchanged": 0,
            "users_pending_activation": 0,
            "records_skipped": 5,
            "warnings": {"Employee status is missing or unmapped."},
            "snapshot_safe": False,
            "item_errors": [],
        }
        result = self._run_sync_with_employee_counts(
            dry_run=True, employee_counts=counts, records_read=5
        )
        log = frappe.get_doc("Rahkaran Sync Log", result["log"])

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "Failed")
        self.assertEqual(log.status, "Failed")
        self.assertEqual(log.dry_run, 1)

    def test_run_sync_preserves_no_changes_for_current_rows(self):
        counts = {
            "employees_created": 0,
            "employees_updated": 0,
            "employees_unchanged": 2,
            "users_created": 0,
            "users_updated": 0,
            "users_unchanged": 2,
            "users_pending_activation": 0,
            "records_skipped": 0,
            "warnings": set(),
            "snapshot_safe": True,
            "item_errors": [],
        }
        result = self._run_sync_with_employee_counts(
            dry_run=False, employee_counts=counts, records_read=2
        )
        log = frappe.get_doc("Rahkaran Sync Log", result["log"])

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "No Changes")
        self.assertEqual(log.status, "No Changes")

    def test_unverified_report_schemas_block_real_sync_and_mark_dry_run_partial(self):
        self.settings.employee_report_status = "Changed"
        real_result = self._run_sync_with_employee_counts(dry_run=False)
        real_log = frappe.get_doc("Rahkaran Sync Log", real_result["log"])

        self.assertFalse(real_result["ok"])
        self.assertEqual(real_result["status"], "Failed")
        self.assertEqual(real_log.status, "Failed")
        self.assertIn("must be verified", real_result["error"])

        dry_result = self._run_sync_with_employee_counts(dry_run=True)
        dry_log = frappe.get_doc("Rahkaran Sync Log", dry_result["log"])
        self.assertTrue(dry_result["ok"])
        self.assertEqual(dry_result["status"], "Partial Success")
        self.assertEqual(dry_log.status, "Partial Success")
        self.assertIn("not verified", dry_log.warning_message)

    def test_organization_stale_link_clear_requires_complete_attested_snapshot(self):
        settings = frappe._dict(
            organization_full_snapshot_verified=1,
            organization_report_status="Verified",
            max_rows=20,
        )
        section = {"rows": [{}, {}]}
        graph = {"node_count": 2, "missing_parents": []}
        self.assertTrue(_organization_snapshot_is_complete(settings, section, graph))

        settings.organization_full_snapshot_verified = 0
        self.assertFalse(_organization_snapshot_is_complete(settings, section, graph))
        settings.organization_full_snapshot_verified = 1
        self.assertFalse(_organization_snapshot_is_complete(settings, {"rows": []}, graph))
        self.assertFalse(
            _organization_snapshot_is_complete(
                settings, {"rows": [{}, {}], "truncated": True}, graph
            )
        )
        self.assertFalse(
            _organization_snapshot_is_complete(
                settings, section, {"node_count": 2, "missing_parents": ["outside"]}
            )
        )

    def test_run_sync_persists_safe_item_details_on_parent_log(self):
        employee_counts = {
            "employees_created": 1,
            "employees_updated": 0,
            "employees_unchanged": 0,
            "users_created": 0,
            "users_updated": 0,
            "users_unchanged": 0,
            "users_pending_activation": 0,
            "records_skipped": 0,
            "warnings": set(),
            "snapshot_safe": True,
            "item_errors": [
                {
                    "source": "Employee Report",
                    "stage": "Employee Validation",
                    "field": "date_of_joining",
                    "employee_code": "E-123",
                    "employee_name": "Test Employee",
                    "safe_reason": "A verified date of joining is required.",
                    "severity": "Error",
                    "result": "Skipped",
                    "action": "Correct the mapping and rerun synchronization.",
                }
            ],
        }
        result = self._run_sync_with_employee_counts(
            dry_run=False, employee_counts=employee_counts, records_read=1
        )
        log = frappe.get_doc("Rahkaran Sync Log", result["log"])

        self.assertTrue(result["ok"])
        self.assertEqual(log.status, "Partial Success")
        self.assertEqual(len(log.item_errors), 1)
        detail = log.item_errors[0]
        self.assertEqual(detail.source, "Employee Report")
        self.assertEqual(detail.employee_code, "E-123")
        self.assertEqual(detail.employee_name, "Test Employee")
        self.assertEqual(detail.severity, "Error")
        self.assertEqual(detail.result, "Skipped")
        self.assertNotIn("national_id", detail.as_dict())
        self.assertNotIn("mobile", detail.as_dict())

    def test_employee_item_error_uses_only_allowed_identity_and_safe_reason(self):
        section = json.loads(json.dumps(self.section))
        section["rows"][0]["statusTitle"] = "UNMAPPED-STATUS"
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }

        result, _, _ = _sync_employees(self.settings, section, organization, False)

        detail = result["item_errors"][0]
        self.assertEqual(detail["employee_code"], section["rows"][0]["employeeCode"])
        self.assertEqual(detail["employee_name"], section["rows"][0]["fullName"])
        self.assertEqual(detail["safe_reason"], "Employee status is missing or unmapped.")
        for forbidden in (self.national_id, section["rows"][0]["mobile"]):
            self.assertNotIn(forbidden, json.dumps(result["item_errors"]))
        self.assertNotIn(section["rows"][0]["nationalId"], json.dumps(result["item_errors"]))

    def test_run_sync_failure_log_never_persists_raw_exception_values(self):
        private_values = (
            f"national_id={self.national_id} password=private-pass "
            "cookie=private-cookie report_row=Person Private"
        )
        result = self._run_sync_with_employee_counts(
            dry_run=False, employee_error=ValueError(private_values)
        )
        log = frappe.get_doc("Rahkaran Sync Log", result["log"])
        settings = frappe.get_single("Rahkaran Settings")

        self.assertFalse(result["ok"])
        self.assertEqual(log.status, "Failed")
        self.assertEqual(log.error_message, "Synchronization failed (ValueError).")
        self.assertEqual(settings.last_sync_error, log.error_message)
        for secret in (self.national_id, "private-pass", "private-cookie", "Person Private"):
            self.assertNotIn(secret, log.error_message)

    def test_create_is_idempotent_and_preserves_national_id_as_text(self):
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with patch("frappe_rahkaran.sync.service._read_section", return_value=self.section):
            first, _, _ = _sync_employees(self.settings, self.section, organization, False)
            employee_name = frappe.db.get_value(
                "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
            )
            user_name = frappe.db.get_value("User", {"username": self.national_id}, "name")
            employee_before = frappe.get_doc("Employee", employee_name).as_dict()
            user_before = frappe.get_doc("User", user_name).as_dict()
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
        self.assertEqual(frappe.db.get_value("User", user_name, "enabled"), 1)
        self.assertEqual(frappe.db.get_value("User", user_name, "send_welcome_email"), 0)
        self.assertEqual(
            frappe.db.get_value("User", user_name, "custom_rahkaran_mobile_managed"), 1
        )
        self.assertEqual(
            frappe.db.get_value("Employee", employee_name, "custom_rahkaran_mobile_managed"), 1
        )
        self.assertEqual(frappe.db.get_value("User", user_name, "custom_rahkaran_managed"), 1)
        self.assertEqual(first["employees_created"], 1)
        employee_after = frappe.get_doc("Employee", employee_name).as_dict()
        user_after = frappe.get_doc("User", user_name).as_dict()
        employee_changes = {
            key: (employee_before.get(key), employee_after.get(key))
            for key in employee_before
            if employee_before.get(key) != employee_after.get(key)
        }
        user_changes = {
            key: (user_before.get(key), user_after.get(key))
            for key in user_before
            if user_before.get(key) != user_after.get(key)
        }
        self.assertEqual(
            second["employees_updated"], 0, f"Employee fields changed: {employee_changes}"
        )
        self.assertEqual(second["employees_unchanged"], 1)
        self.assertEqual(first["users_pending_activation"], 0)
        self.assertEqual(second["users_pending_activation"], 0)
        self.assertEqual(second["users_updated"], 0, f"User fields changed: {user_changes}")

    def test_user_full_name_converges_after_employee_name_split(self):
        user_name, created = _upsert_user(
            self.national_id, "نام آزمایشی کامل", None, "Active", self.settings, False
        )
        self.assertEqual(created, "created")

        user = frappe.get_doc("User", user_name)
        user.first_name = "نام"
        user.middle_name = "میانی"
        user.last_name = "آزمایشی کامل"
        user.save(ignore_permissions=True)

        updated_name, updated = _upsert_user(
            self.national_id, "نام آزمایشی کامل", None, "Active", self.settings, False
        )
        self.assertEqual(updated_name, user_name)
        self.assertEqual(updated, "updated")
        user = frappe.get_doc("User", user_name)
        self.assertEqual(user.full_name, "نام آزمایشی کامل")
        self.assertFalse(user.middle_name)
        self.assertFalse(user.last_name)

        _, repeated = _upsert_user(
            self.national_id, "نام آزمایشی کامل", None, "Active", self.settings, False
        )
        self.assertEqual(repeated, "unchanged")

    def test_duplicate_source_mobile_does_not_block_user_creation(self):
        shared_mobile = f"09{uuid4().int % 10**9:09d}"
        owner_token = uuid4().hex
        frappe.get_doc(
            {
                "doctype": "User",
                "email": f"mobile-owner-{owner_token}@example.test",
                "username": f"mobile-owner-{owner_token}",
                "first_name": "Mobile Owner",
                "user_type": "System User",
                "mobile_no": shared_mobile,
            }
        ).insert(ignore_permissions=True)
        self.section["rows"][0]["mobile"] = shared_mobile
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }

        result, _, _ = _sync_employees(self.settings, self.section, organization, False)

        user_name = frappe.db.get_value("User", {"username": self.national_id}, "name")
        self.assertTrue(user_name)
        self.assertFalse(frappe.db.get_value("User", user_name, "mobile_no"))
        self.assertEqual(result["users_created"], 1)
        self.assertEqual(result["users_mobile_conflicts"], 1)
        conflict = next(item for item in result["item_errors"] if item["field"] == "mobile_no")
        self.assertEqual(conflict["severity"], "Warning")
        self.assertNotIn(shared_mobile, json.dumps(result["item_errors"]))

    def test_integration_disabled_user_can_be_reactivated_but_manual_disable_is_preserved(self):
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": f"{self.national_id}@example.test",
                "username": self.national_id,
                "first_name": "Test Employee",
                "user_type": "System User",
                "enabled": 1,
                "custom_rahkaran_managed": 1,
                USER_DISABLED_BY_SYNC_FIELD: 0,
            }
        ).insert(ignore_permissions=True)

        user.add_roles("Employee")
        original_roles = {row.role for row in user.roles}
        result = _upsert_user(
            self.national_id, "Test Employee", None, "Inactive", self.settings, False
        )[1]
        self.assertEqual(result, "updated_inactive")
        self.assertEqual(frappe.db.get_value("User", user.name, "enabled"), 0)
        self.assertEqual(frappe.db.get_value("User", user.name, USER_DISABLED_BY_SYNC_FIELD), 1)
        user.reload()
        self.assertEqual({row.role for row in user.roles}, original_roles)

        result = _upsert_user(
            self.national_id, "Test Employee", None, "Active", self.settings, False
        )[1]
        self.assertEqual(result, "updated")
        user.reload()
        self.assertEqual(user.enabled, 1)
        self.assertEqual(user.get(USER_DISABLED_BY_SYNC_FIELD), 0)
        self.assertEqual({row.role for row in user.roles}, original_roles)

    def test_manual_status_change_clears_sync_disable_marker_and_is_not_reversed(self):
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": f"{self.national_id}@example.test",
                "username": self.national_id,
                "first_name": "Test Employee",
                "user_type": "System User",
                "enabled": 0,
                "custom_rahkaran_managed": 1,
                USER_DISABLED_BY_SYNC_FIELD: 1,
            }
        ).insert(ignore_permissions=True)

        user.enabled = 1
        user.save(ignore_permissions=True)
        self.assertEqual(user.get(USER_DISABLED_BY_SYNC_FIELD), 0)
        user.enabled = 0
        user.save(ignore_permissions=True)
        self.assertEqual(user.get(USER_DISABLED_BY_SYNC_FIELD), 0)
        result = _upsert_user(
            self.national_id, "Test Employee", None, "Active", self.settings, False
        )[1]
        self.assertEqual(result, "pending_activation")
        self.assertEqual(frappe.db.get_value("User", user.name, "enabled"), 0)

    def test_blank_rahkaran_mobile_preserves_manually_entered_user_mobile(self):
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": f"{self.national_id}@example.test",
                "username": self.national_id,
                "first_name": "Test Employee",
                "user_type": "System User",
                "enabled": 1,
                "mobile_no": self.mobile,
                "custom_rahkaran_managed": 1,
                USER_DISABLED_BY_SYNC_FIELD: 0,
            }
        ).insert(ignore_permissions=True)
        result = _upsert_user(
            self.national_id, "Test Employee", None, "Active", self.settings, False
        )[1]
        self.assertEqual(result, "unchanged")
        self.assertEqual(frappe.db.get_value("User", user.name, "mobile_no"), self.mobile)

    def test_source_mobile_updates_owned_values_and_preserves_manual_overrides(self):
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }

        def sync_once():
            with patch("frappe_rahkaran.sync.service._read_section", return_value=self.section):
                return _sync_employees(self.settings, self.section, organization, False)[0]

        sync_once()
        employee_name = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        user_name = frappe.db.get_value("User", {"username": self.national_id}, "name")
        self.assertTrue(employee_name)
        self.assertTrue(user_name)
        self.assertEqual(frappe.db.get_value("Employee", employee_name, "cell_number"), self.mobile)
        self.assertEqual(frappe.db.get_value("User", user_name, "mobile_no"), self.mobile)
        self.assertEqual(
            frappe.db.get_value("Employee", employee_name, "custom_rahkaran_mobile_managed"), 1
        )
        self.assertEqual(
            frappe.db.get_value("User", user_name, "custom_rahkaran_mobile_managed"), 1
        )

        self.section["rows"][0]["mobile"] = self.mobile_next
        sync_once()
        self.assertEqual(
            frappe.db.get_value("Employee", employee_name, "cell_number"), self.mobile_next
        )
        self.assertEqual(frappe.db.get_value("User", user_name, "mobile_no"), self.mobile_next)

        employee = frappe.get_doc("Employee", employee_name)
        employee.cell_number = "09350000000"
        employee.save(ignore_permissions=True)
        user = frappe.get_doc("User", user_name)
        user.mobile_no = "09360000000"
        user.save(ignore_permissions=True)
        self.assertEqual(employee.get("custom_rahkaran_mobile_managed"), 0)
        self.assertEqual(user.get("custom_rahkaran_mobile_managed"), 0)

        self.section["rows"][0]["mobile"] = self.mobile_third
        sync_once()
        self.assertEqual(
            frappe.db.get_value("Employee", employee_name, "cell_number"), "09350000000"
        )
        self.assertEqual(frappe.db.get_value("User", user_name, "mobile_no"), "09360000000")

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
        self.assertEqual(result["users_created"], 1)
        self.assertEqual(result["users_pending_employee"], 1)
        self.assertFalse(
            frappe.db.exists("Employee", {"custom_rahkaran_employee_id": self.external_id})
        )
        user_name = frappe.db.get_value("User", {"username": self.national_id}, "name")
        self.assertTrue(user_name)
        self.assertEqual(frappe.db.get_value("User", user_name, "enabled"), 0)
        self.assertEqual(frappe.db.get_value("User", user_name, "custom_rahkaran_managed"), 1)
        self.assertNotIn("Rahkaran Employee", frappe.get_roles(user_name))
        self.assertNotIn("Support Team", frappe.get_roles(user_name))
        self.assertFalse(result["snapshot_safe"])

    def test_dry_run_without_hire_date_predicts_pending_user_without_writes(self):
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
            result, _, _ = _sync_employees(self.settings, self.section, organization, True)
        self.assertEqual(result["users_created"], 1)
        self.assertEqual(result["users_pending_employee"], 1)
        self.assertFalse(
            frappe.db.exists("Employee", {"custom_rahkaran_employee_id": self.external_id})
        )
        self.assertFalse(frappe.db.exists("User", {"username": self.national_id}))

    def test_historical_exit_without_employee_does_not_create_a_user(self):
        self.settings.employee_field_mapping = json.dumps(
            {
                "employee_id": "id",
                "national_id": "nationalId",
                "full_name": "fullName",
                "employee_status": "statusTitle",
            }
        )
        self.section["rows"][0]["statusTitle"] = "غیر فعال"
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        result, _, _ = _sync_employees(self.settings, self.section, organization, False)
        self.assertEqual(result["users_created"], 0)
        self.assertFalse(
            any(error["field"] == "date_of_joining" for error in result["item_errors"])
        )
        self.assertFalse(frappe.db.exists("User", {"username": self.national_id}))
        self.assertFalse(
            frappe.db.exists("Employee", {"custom_rahkaran_employee_id": self.external_id})
        )

    def test_employee_failure_preserves_existing_active_user_and_removes_employee_role(self):
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": f"{self.national_id}@example.test",
                "username": self.national_id,
                "first_name": "Test Employee",
                "user_type": "System User",
                "enabled": 1,
                "custom_rahkaran_managed": 1,
            }
        ).insert(ignore_permissions=True)
        user.add_roles("Rahkaran Employee")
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
        self.assertEqual(result["users_pending_employee"], 1)
        self.assertEqual(frappe.db.get_value("User", user.name, "enabled"), 1)
        self.assertNotIn("Rahkaran Employee", frappe.get_roles(user.name))

    def test_existing_employee_with_blank_demographics_accepts_verified_source_values(self):
        section = json.loads(json.dumps(self.section))
        section["columns"].extend(
            [
                {"name": "employmentTypeId", "label": "employmentTypeId"},
                {"name": "employmentTypeTitle", "label": "employmentTypeTitle"},
            ]
        )
        section["rows"][0].update(
            {
                "employmentTypeId": f"ET-{uuid4().hex}",
                "employmentTypeTitle": f"نوع {uuid4().hex[:8]}",
            }
        )
        self.settings.employee_field_mapping = json.dumps(
            {
                "employee_id": "id",
                "employee_number": "employeeCode",
                "national_id": "nationalId",
                "full_name": "fullName",
                "employee_status": "statusTitle",
                "date_of_joining": "hireDate",
                "date_of_birth": "dateOfBirth",
                "gender": "gender",
                "employment_type_id": "employmentTypeId",
                "employment_type": "employmentTypeTitle",
            }
        )
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with patch("frappe_rahkaran.sync.service._read_section", return_value=section):
            first, _, _ = _sync_employees(self.settings, section, organization, False)
        employee = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        user = frappe.db.get_value("Employee", employee, "user_id")
        self.assertTrue(employee)
        self.assertTrue(user)
        frappe.db.set_value("Employee", employee, {"gender": None, "date_of_birth": None})
        section["rows"][0]["employmentTypeTitle"] += " Updated"
        with patch("frappe_rahkaran.sync.service._read_section", return_value=section):
            result, _, _ = _sync_employees(self.settings, section, organization, False)

        self.assertEqual(result["employment_types_updated"], 1)
        self.assertEqual(
            frappe.db.get_value("Employee", employee, "employment_type"),
            section["rows"][0]["employmentTypeTitle"],
        )
        self.assertEqual(frappe.db.get_value("Employee", employee, "gender"), "Male")
        self.assertEqual(
            str(frappe.db.get_value("Employee", employee, "date_of_birth")), "1990-01-01"
        )
        self.assertEqual(frappe.db.get_value("User", user, "enabled"), 1)

    def test_new_rahkaran_gender_and_jalali_birth_date_replace_temporary_values(self):
        from frappe_rahkaran.sync.service import _mapping

        section = json.loads(json.dumps(self.section))
        section["columns"].extend(
            [
                {"name": "genderTitle", "label": "genderTitle"},
                {"name": "birthDatePersian", "label": "birthDatePersian"},
            ]
        )
        section["rows"][0].update(
            {"gender": 2, "genderTitle": "مؤنث", "birthDatePersian": "1371/06/06"}
        )
        mapping = json.loads(self.settings.employee_field_mapping)
        mapping.pop("gender", None)
        mapping.pop("gender_title", None)
        mapping.pop("date_of_birth", None)
        self.settings.employee_field_mapping = json.dumps(mapping, ensure_ascii=False)
        mapped = _mapping(self.settings, "employee", {
                "employee_id", "employee_number", "national_id", "full_name", "mobile_no",
                "employee_status", "date_of_joining", "date_of_birth", "gender", "gender_title",
                "employment_type", "employment_type_id", "department_id", "department_name",
                "designation_id", "designation_name", "manager_id", "first_name", "last_name",
            }, section["columns"])
        self.assertEqual(mapped["gender"], "gender")
        self.assertEqual(mapped["gender_title"], "genderTitle")
        self.assertEqual(mapped["date_of_birth"], "birthDatePersian")
        self.settings.employee_field_mapping = json.dumps(mapped, ensure_ascii=False)
        organization = {
            "employee_facts": {}, "ambiguous_employee_facts": set(),
            "department_ids": set(), "designation_ids": set(),
        }
        with patch("frappe_rahkaran.sync.service._read_section", return_value=section):
            result, _, _ = _sync_employees(self.settings, section, organization, False)
        employee = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        frappe.db.set_value(
            "Employee",
            employee,
            {
                "gender": "Male",
                "date_of_birth": "2021-03-21",
                "custom_rahkaran_gender_managed": 0,
                "custom_rahkaran_birth_date_managed": 0,
            },
        )
        with patch("frappe_rahkaran.sync.service._read_section", return_value=section):
            result, _, _ = _sync_employees(self.settings, section, organization, False)
        self.assertEqual(frappe.db.get_value("Employee", employee, "gender"), "Female")
        self.assertEqual(
            str(frappe.db.get_value("Employee", employee, "date_of_birth")), "1992-08-28"
        )
        self.assertFalse(
            any(row["field"] in {"gender", "date_of_birth"} for row in result["item_errors"])
        )

    def test_invalid_or_empty_demographics_are_logged_without_blocking_employee_or_user_sync(self):
        section = json.loads(json.dumps(self.section))
        section["columns"].extend(
            [
                {"name": "genderTitle", "label": "genderTitle"},
                {"name": "birthDatePersian", "label": "birthDatePersian"},
            ]
        )
        section["rows"][0].update(
            {"gender": 1, "genderTitle": "مذکر", "birthDatePersian": "1371/06/06"}
        )
        mapping = json.loads(self.settings.employee_field_mapping)
        mapping.update(
            {"gender": "gender", "gender_title": "genderTitle", "date_of_birth": "birthDatePersian"}
        )
        self.settings.employee_field_mapping = json.dumps(mapping, ensure_ascii=False)
        organization = {
            "employee_facts": {}, "ambiguous_employee_facts": set(),
            "department_ids": set(), "designation_ids": set(),
        }
        with patch("frappe_rahkaran.sync.service._read_section", return_value=section):
            first, _, _ = _sync_employees(self.settings, section, organization, False)
        employee = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        user = frappe.db.get_value("Employee", employee, "user_id")
        frappe.db.set_value(
            "Employee",
            employee,
            {
                "gender": "Male",
                "date_of_birth": "2021-03-21",
                "custom_rahkaran_gender_managed": 0,
                "custom_rahkaran_birth_date_managed": 0,
            },
        )
        section["rows"][0].update(
            {"gender": 9, "genderTitle": "نامعتبر", "birthDatePersian": "1394/12/30"}
        )
        with patch("frappe_rahkaran.sync.service._read_section", return_value=section):
            result, _, _ = _sync_employees(self.settings, section, organization, False)

        self.assertGreaterEqual(first["employees_created"], 1)
        self.assertEqual(frappe.db.get_value("Employee", employee, "gender"), "Male")
        self.assertEqual(
            str(frappe.db.get_value("Employee", employee, "date_of_birth")), "2021-03-21"
        )
        self.assertEqual(frappe.db.get_value("User", user, "enabled"), 1)
        self.assertEqual(
            {
                row["field"]
                for row in result["item_errors"]
                if row["stage"] == "Demographic Validation"
            },
            {"gender", "gender_title", "date_of_birth"},
        )

    def test_employee_savepoint_keeps_later_employee_and_creates_safe_user(self):
        import frappe_rahkaran.sync.service as sync_service

        second = json.loads(json.dumps(self.section))
        second_row = json.loads(json.dumps(second["rows"][0]))
        second_row.update(
            {
                "id": f"{self.external_id}-second",
                "employeeCode": f"E-{uuid4().hex[:8]}",
                "nationalId": f"{uuid4().int % 10**10:010d}",
                "mobile": f"09{uuid4().int % 10**9:09d}",
                "fullName": "کارمند دوم آزمایشی",
            }
        )
        second["rows"].append(second_row)
        original_insert = sync_service._insert_employee_from_sync

        def insert_then_fail_one(doc):
            original_insert(doc)
            if doc.get("custom_rahkaran_employee_id") == self.external_id:
                raise frappe.ValidationError(f"Rejected row {self.national_id} {self.mobile}")

        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with (
            patch("frappe_rahkaran.sync.service._read_section", return_value=second),
            patch(
                "frappe_rahkaran.sync.service._insert_employee_from_sync",
                side_effect=insert_then_fail_one,
            ),
        ):
            result, _, _ = _sync_employees(self.settings, second, organization, False)

        failed_user = self.national_id
        second_user = second_row["nationalId"]
        self.assertFalse(
            frappe.db.exists("Employee", {"custom_rahkaran_employee_id": self.external_id})
        )
        self.assertTrue(
            frappe.db.exists("Employee", {"custom_rahkaran_employee_id": second_row["id"]})
        )
        self.assertEqual(frappe.db.get_value("User", {"username": failed_user}, "enabled"), 0)
        self.assertTrue(frappe.db.exists("User", {"username": second_user}))
        self.assertEqual(result["employees_created"], 1)
        self.assertEqual(result["users_created"], 2)
        self.assertEqual(result["users_failed"], 0)
        self.assertEqual(result["records_skipped"], 1)
        employee_error = next(
            item for item in result["item_errors"] if item["stage"] == "Employee Upsert"
        )
        self.assertEqual(employee_error["employee_code"], self.section["rows"][0]["employeeCode"])
        self.assertNotIn(self.national_id, employee_error["safe_reason"])
        self.assertNotIn(self.mobile, employee_error["safe_reason"])

    def test_user_savepoint_rolls_back_failed_user_and_continues(self):
        import frappe_rahkaran.sync.service as sync_service

        second = json.loads(json.dumps(self.section))
        second_row = json.loads(json.dumps(second["rows"][0]))
        second_row.update(
            {
                "id": f"{self.external_id}-second",
                "employeeCode": f"E-{uuid4().hex[:8]}",
                "nationalId": f"{uuid4().int % 10**10:010d}",
                "mobile": f"09{uuid4().int % 10**9:09d}",
                "fullName": "کارمند دوم آزمایشی",
            }
        )
        second["rows"].append(second_row)
        original_upsert = sync_service._upsert_user

        def create_then_fail_one(national_id, *args, **kwargs):
            result = original_upsert(national_id, *args, **kwargs)
            dry_run = kwargs.get("dry_run", args[-1] if args else False)
            if national_id == self.national_id and not dry_run:
                raise frappe.ValidationError(f"User write failed for {self.national_id}")
            return result

        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with (
            patch("frappe_rahkaran.sync.service._read_section", return_value=second),
            patch("frappe_rahkaran.sync.service._upsert_user", side_effect=create_then_fail_one),
        ):
            result, _, _ = _sync_employees(self.settings, second, organization, False)

        self.assertTrue(
            frappe.db.exists("Employee", {"custom_rahkaran_employee_id": self.external_id})
        )
        self.assertFalse(frappe.db.exists("User", {"username": self.national_id}))
        self.assertTrue(frappe.db.exists("User", {"username": second_row["nationalId"]}))
        self.assertEqual(result["employees_created"], 2)
        self.assertEqual(result["users_created"], 1)
        self.assertEqual(result["users_failed"], 1)
        self.assertEqual(result["records_skipped"], 1)
        user_error = next(
            item
            for item in result["item_errors"]
            if item["stage"] == "User Processing" and item["field"] == "user"
        )
        self.assertNotIn(self.national_id, user_error["safe_reason"])

    def test_bulk_user_insert_uses_and_restores_frappe_import_flag(self):
        from frappe_rahkaran.sync.service import _insert_user_from_sync

        previous = getattr(frappe.flags, "in_import", None)

        class FakeUser:
            def insert(self, **kwargs):
                self.kwargs = kwargs
                self.import_context = frappe.flags.in_import

        user = FakeUser()
        _insert_user_from_sync(user)

        self.assertTrue(user.import_context)
        self.assertEqual(user.kwargs, {"ignore_permissions": True, "ignore_mandatory": True})
        self.assertEqual(getattr(frappe.flags, "in_import", None), previous)

    def test_user_insert_failure_keeps_sanitized_detail_in_item_errors(self):
        import frappe_rahkaran.sync.service as sync_service

        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with (
            patch(
                "frappe_rahkaran.sync.service._read_section",
                return_value=self.section,
            ),
            patch(
                "frappe_rahkaran.sync.service._upsert_user_isolated",
                side_effect=frappe.ValidationError("Throttled"),
            ),
        ):
            result, _, _ = sync_service._sync_employees(
                self.settings, self.section, organization, False
            )

        user_error = next(
            item
            for item in result["item_errors"]
            if item["stage"] == "User Processing" and item["field"] == "user"
        )
        self.assertIn("Throttled", user_error["safe_reason"])
        self.assertNotIn(self.national_id, user_error["safe_reason"])

    def test_employee_user_link_savepoint_reverts_only_failed_link(self):
        import frappe_rahkaran.sync.service as sync_service

        second = json.loads(json.dumps(self.section))
        second_row = json.loads(json.dumps(second["rows"][0]))
        second_row.update(
            {
                "id": f"{self.external_id}-second",
                "employeeCode": f"E-{uuid4().hex[:8]}",
                "nationalId": f"{uuid4().int % 10**10:010d}",
                "mobile": f"09{uuid4().int % 10**9:09d}",
                "fullName": "کارمند دوم آزمایشی",
            }
        )
        second["rows"].append(second_row)
        original_link = sync_service._link_employee_user

        def link_then_fail_first(doc, user_name):
            result = original_link(doc, user_name)
            if (
                doc.doctype == "Employee"
                and doc.get("custom_rahkaran_employee_id") == self.external_id
                and doc.user_id
            ):
                raise frappe.ValidationError("Employee user link rejected")
            return result

        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with (
            patch("frappe_rahkaran.sync.service._read_section", return_value=second),
            patch(
                "frappe_rahkaran.sync.service._link_employee_user",
                side_effect=link_then_fail_first,
            ),
        ):
            result, _, _ = _sync_employees(self.settings, second, organization, False)

        first_employee = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        second_employee = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": second_row["id"]}, "name"
        )
        self.assertTrue(first_employee)
        self.assertTrue(second_employee)
        self.assertFalse(frappe.db.get_value("Employee", first_employee, "user_id"))
        self.assertEqual(
            frappe.db.get_value("User", {"username": self.national_id}, "enabled"),
            0,
        )
        self.assertEqual(
            frappe.db.get_value("Employee", second_employee, "user_id"),
            second_row["nationalId"] + "@example.test",
        )
        self.assertEqual(result["employees_created"], 2)
        self.assertEqual(result["records_skipped"], 1)
        self.assertTrue(any(item["stage"] == "User Link" for item in result["item_errors"]))

    def test_user_links_to_employee_with_optional_hr_fields_blank(self):
        import frappe_rahkaran.sync.service as sync_service

        self.section["rows"][0]["gender"] = ""
        self.section["rows"][0]["dateOfBirth"] = ""
        organization = {
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
        }
        with patch(
            "frappe_rahkaran.sync.service._read_section",
            return_value=self.section,
        ):
            result, _, _ = sync_service._sync_employees(
                self.settings, self.section, organization, False
            )

        employee_name = frappe.db.get_value(
            "Employee", {"custom_rahkaran_employee_id": self.external_id}, "name"
        )
        self.assertTrue(employee_name)
        self.assertEqual(
            frappe.db.get_value("Employee", employee_name, "user_id"),
            f"{self.national_id}@example.test",
        )
        self.assertEqual(result["users_failed"], 0)
        self.assertEqual(result["users_pending_employee"], 0)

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

    def test_unapproved_snapshot_warning_does_not_make_noop_partial(self):
        employee_counts = {
            "employees_created": 0,
            "employees_updated": 0,
            "employees_unchanged": 2,
            "users_created": 0,
            "users_updated": 0,
            "users_pending_activation": 0,
            "users_pending_employee": 0,
            "records_skipped": 0,
            "item_errors": [],
        }
        organization = {"organization_skipped": 0}
        warning = (
            "Bulk deactivation skipped: full Snapshot, valid rows and exact count were not approved"
        )
        self.assertEqual(
            _sync_outcome_status(False, 2, employee_counts, organization, [warning]),
            "No Changes",
        )
        self.assertEqual(
            _sync_outcome_status(
                False, 2, employee_counts, organization, ["Employee validation failed."]
            ),
            "Partial Success",
        )

    def test_organization_facts_use_configured_date_mapping_and_fixed_employee_code_join(self):
        self.settings.organization_report_path = "/reports/org"
        self.settings.organization_report_title = "Org"
        self.settings.organization_report_status = "Verified"
        self.settings.organization_field_mapping = json.dumps(
            {"employee_number": "EmployeeCode", "date_of_joining": "HireDate"}
        )
        section = {
            "title": "Org",
            "columns": [
                {"name": name, "label": name}
                for name in (
                    "NodeKey",
                    "ParentKey",
                    "NodeType",
                    "DepartmentCode",
                    "DepartmentTitle",
                    "PostCode",
                    "PostTitle",
                    "EmployeeCode",
                    "JobTitle",
                    "HireDate",
                    "JobGroupCode",
                    "JobGroupTitle",
                    "JobClassTitle",
                    "CostCenterTitle",
                )
            ],
            "rows": [
                {
                    "NodeKey": "unit",
                    "ParentKey": "",
                    "NodeType": "unit",
                    "EmployeeCode": "00123",
                    "HireDate": "1394/06/31",
                    "JobGroupCode": "",
                    "JobGroupTitle": "",
                    "JobClassTitle": "",
                    "CostCenterTitle": "",
                }
            ],
        }
        persistence = {
            "created": 0,
            "updated": 0,
            "unchanged": 1,
            "missing_parent_nodes": 0,
            "stale_employee_links_cleared": 0,
        }
        with (
            patch("frappe_rahkaran.sync.service.read_report", return_value=[section]),
            patch(
                "frappe_rahkaran.sync.service.persist_organization_graph",
                return_value=persistence,
            ),
        ):
            result = _sync_organization(self.settings, dry_run=True)
        self.assertEqual(result["employee_facts"]["00123"]["date_of_joining"], "1394/06/31")

    def test_organization_mapping_cannot_change_employee_identity_join(self):
        self.settings.organization_report_path = "/reports/org"
        self.settings.organization_report_title = "Org"
        self.settings.organization_field_mapping = json.dumps(
            {"employee_number": "EmployeeName", "date_of_joining": "EmploymentDate"}
        )
        section = {
            "title": "Org",
            "columns": [
                {"name": name, "label": name}
                for name in (
                    "NodeKey",
                    "ParentKey",
                    "NodeType",
                    "EmployeeCode",
                    "EmployeeName",
                    "DepartmentCode",
                    "DepartmentTitle",
                    "PostCode",
                    "PostTitle",
                    "JobTitle",
                    "EmploymentDate",
                )
            ],
            "rows": [
                {
                    "NodeKey": "unit",
                    "ParentKey": "",
                    "NodeType": "unit",
                    "EmployeeCode": "00123",
                    "EmployeeName": "Test",
                    "EmploymentDate": "1394/06/31",
                }
            ],
        }
        with patch("frappe_rahkaran.sync.service.read_report", return_value=[section]):
            with self.assertRaises(frappe.ValidationError):
                _sync_organization(self.settings, dry_run=True)
