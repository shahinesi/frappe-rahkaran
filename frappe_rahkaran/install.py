import json

import frappe

from frappe_rahkaran.organization import (
    ensure_employee_issue_role,
    sync_existing_employee_issue_roles,
)
from frappe_rahkaran.rahkaran.doctype.rahkaran_settings.rahkaran_settings import (
    reconcile_schedule,
)
from frappe_rahkaran.sync.mappings import (
    BRANCH_COST_CENTER_MAPPING_DEFAULTS,
    EMPLOYEE_REPORT_MAPPING_DEFAULTS,
    ORGANIZATION_REPORT_MAPPING_DEFAULTS,
)
from frappe_rahkaran.sync.organization_persistence import DEFAULT_COST_CENTER_CODE_PATTERN

EMPLOYEE_REPORT_DEFAULTS = EMPLOYEE_REPORT_MAPPING_DEFAULTS
ORGANIZATION_REPORT_DEFAULTS = ORGANIZATION_REPORT_MAPPING_DEFAULTS
LEGACY_EMPLOYEE_MAPPINGS = [
    {
        "employee_id": "employeeCode",
        "employee_number": "employeeCode",
        "national_id": "nationalId",
        "full_name": "fullName",
        "mobile_no": "mobile",
        "employee_status": "employeeStatusTitle",
    }
]
LEGACY_ORGANIZATION_MAPPINGS = [
    {"employee_id": "EmployeeCode", "date_of_joining": "EmploymentDate"},
    {"employee_number": "EmployeeCode", "date_of_joining": "EmploymentDate"},
]


def ensure_settings_singleton():
    """Insert Singleton defaults once; frappe.db.exists always succeeds for Singles."""
    if not frappe.db.sql(
        "select 1 from `tabSingles` where doctype = %s limit 1", ("Rahkaran Settings",)
    ):
        frappe.get_doc({"doctype": "Rahkaran Settings"}).insert(ignore_permissions=True)


def ensure_office_profile_defaults():
    """Fill verified Rahkaran profile defaults without overwriting custom settings or secrets."""
    if not frappe.db.exists("DocType", "Rahkaran Settings"):
        return
    settings = frappe.get_single("Rahkaran Settings")
    values = {}
    defaults = {
        "base_url": "https://ircarpet-r.abramad.cloud",
        "employee_report_path": "/DataSources/009_EmployeeStatusList",
        "organization_report_path": "/DataSources/008_organizational_structure_tree",
        "organization_report_title": "OrganizationalPostJobs",
        "email_domain": "ircarpet-r.com",
        "active_status_values": '["فعال", "جدید"]',
        "session_ttl_minutes": 30,
        "schedule_type": "Daily",
        "daily_time": "00:00:00",
        "cost_center_code_pattern": (
            r"^(?P<code>[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)-(?P<name>.+)$"
        ),
    }
    for fieldname, value in defaults.items():
        if not settings.get(fieldname):
            values[fieldname] = value
    # Frappe's HTML sanitizer can strip the named groups from the built-in
    # expression. Repair only this exact previously stored corrupted value.
    if settings.get("cost_center_code_pattern") == (
        "^(?P<code>[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)-(?P.+)$</code>"
    ):
        values["cost_center_code_pattern"] = DEFAULT_COST_CENTER_CODE_PATTERN
    # Move only the known built-in employee report profile forward. A site
    # administrator's custom report path or title must remain untouched.
    if settings.get("employee_report_path") == "/DataSources/007_ActiveEmployeeList":
        values["employee_report_path"] = "/DataSources/009_EmployeeStatusList"
    if settings.get("employee_report_path") in (
        "/DataSources/007_ActiveEmployeeList",
        "/DataSources/009_EmployeeStatusList",
    ) and settings.get("employee_report_title") in (None, "", "ActiveEmployees"):
        # The expanded report's verified section includes new hires and exits.
        # Preserve explicitly configured titles for other report profiles.
        values["employee_report_title"] = "EmployeeStatuses"
    if not settings.get("inactive_status_values") or settings.get("inactive_status_values") == "[]":
        values["inactive_status_values"] = '["غیر فعال"]'
    # The expanded status report marks new hires as "جدید" (state 1). Migrate
    # only the previous built-in active mapping; leave administrator choices intact.
    version = int(settings.get("mapping_defaults_version") or 0)
    if version < 4 and settings.get("active_status_values") == '["فعال"]':
        values["active_status_values"] = '["فعال", "جدید"]'
    if not settings.get("default_company") and frappe.db.exists("Company", "شهرفرش"):
        values["default_company"] = "شهرفرش"

    def _mapping(fieldname, default, legacy):
        current = settings.get(fieldname)
        try:
            parsed = json.loads(current or "{}")
        except (TypeError, ValueError):
            return False
        if not isinstance(parsed, dict):
            return False
        if any(parsed == old for old in legacy):
            parsed = {}
        # Add new verified defaults without replacing administrator-selected mappings.
        # Persisting the merged object also makes the defaults visible/editable in Settings.
        version = int(settings.get("mapping_defaults_version") or 0)
        merged = {**default, **parsed}
        # `dateOfBirth` was the previous source mapping. The verified Rahkaran
        # API now exposes the Jalali `birthDatePersian` field.
        if (
            fieldname == "employee_field_mapping"
            and version < 2
            and parsed.get("date_of_birth") == "dateOfBirth"
        ):
            merged["date_of_birth"] = default["date_of_birth"]
        if fieldname == "employee_field_mapping" and version < 3:
            # Only replace the known old status source. Preserve every other
            # administrator-selected mapping while adding the new exit date.
            if parsed.get("employee_status") == "employeeStatusTitle":
                merged["employee_status"] = default["employee_status"]
        if merged != parsed and version < 3:
            values[fieldname] = json.dumps(merged, ensure_ascii=False, separators=(",", ":"))
        return True

    valid_employee_mapping = _mapping(
        "employee_field_mapping", EMPLOYEE_REPORT_DEFAULTS, LEGACY_EMPLOYEE_MAPPINGS
    )
    valid_organization_mapping = _mapping(
        "organization_field_mapping", ORGANIZATION_REPORT_DEFAULTS, LEGACY_ORGANIZATION_MAPPINGS
    )
    try:
        branch_mapping = json.loads(settings.get("branch_cost_center_mapping") or "{}")
    except (TypeError, ValueError):
        branch_mapping = None
    if isinstance(branch_mapping, dict) and int(settings.get("mapping_defaults_version") or 0) < 3:
        merged_branch_mapping = {**BRANCH_COST_CENTER_MAPPING_DEFAULTS, **branch_mapping}
        if merged_branch_mapping != branch_mapping:
            values["branch_cost_center_mapping"] = json.dumps(
                merged_branch_mapping, ensure_ascii=False, separators=(",", ":")
            )
    if valid_employee_mapping and valid_organization_mapping and isinstance(branch_mapping, dict):
        values["mapping_defaults_version"] = 4
    for report_type in ("employee", "organization"):
        fields_to_invalidate = (
            f"{report_type}_report_path",
            f"{report_type}_report_title",
            f"{report_type}_field_mapping",
        )
        if report_type == "employee":
            fields_to_invalidate += ("active_status_values",)
        if any(
            fieldname in values
            for fieldname in fields_to_invalidate
        ):
            values[f"{report_type}_report_status"] = "Not Checked"
            values[f"{report_type}_report_validated_at"] = None
    if values:
        settings.db_set(values, update_modified=False)


def after_install():
    """Create app-owned role permissions and the single settings record."""
    ensure_employee_issue_role()
    ensure_settings_singleton()
    ensure_office_profile_defaults()
    sync_existing_employee_issue_roles()
    reconcile_schedule()


def after_migrate():
    """Keep app metadata and singleton settings initialized after migrations."""
    if frappe.db.exists("DocType", "Insights Dashboard v3"):
        from frappe_rahkaran.reporting.workforce_localization import (
            fix_workforce_exit_series,
            link_workforce_dashboard,
            refresh_exit_department_query,
        )

        link_workforce_dashboard()
        fix_workforce_exit_series()
        refresh_exit_department_query()
    backfill_organization_source_order()
    if frappe.db.exists("DocType", "Issue"):
        ensure_employee_issue_role()
        sync_existing_employee_issue_roles()
    if frappe.db.exists("DocType", "Rahkaran Settings"):
        ensure_settings_singleton()
        ensure_office_profile_defaults()
        reconcile_schedule(frappe.get_single("Rahkaran Settings"))


def backfill_organization_source_order():
    """Preserve the existing Frappe Tree order when introducing source ordering.

    Existing nodes have no original report row index. Their nested-set preorder
    is the durable order from the previously synchronized tree, so use it only
    for rows that have not yet received an explicit source order from a later
    Rahkaran synchronization.
    """
    doctype = "Rahkaran Organization Node"
    if not frappe.db.exists("DocType", doctype) or not frappe.db.has_column(
        doctype, "source_order"
    ):
        return

    frappe.db.sql(
        """UPDATE `tabRahkaran Organization Node`
           SET source_order = lft
           WHERE (source_order IS NULL OR source_order = 0)
             AND lft IS NOT NULL AND lft > 0"""
    )
