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
        "employee_report_path": "/DataSources/007_ActiveEmployeeList",
        "employee_report_title": "ActiveEmployees",
        "organization_report_path": "/DataSources/008_organizational_structure_tree",
        "organization_report_title": "OrganizationalPostJobs",
        "email_domain": "ircarpet-r.com",
        "active_status_values": '["فعال"]',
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
        if merged != parsed and version < 2:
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
    if isinstance(branch_mapping, dict) and int(settings.get("mapping_defaults_version") or 0) < 2:
        merged_branch_mapping = {**BRANCH_COST_CENTER_MAPPING_DEFAULTS, **branch_mapping}
        if merged_branch_mapping != branch_mapping:
            values["branch_cost_center_mapping"] = json.dumps(
                merged_branch_mapping, ensure_ascii=False, separators=(",", ":")
            )
    if valid_employee_mapping and valid_organization_mapping and isinstance(branch_mapping, dict):
        values["mapping_defaults_version"] = 2
    for report_type in ("employee", "organization"):
        if any(
            fieldname in values
            for fieldname in (
                f"{report_type}_report_path",
                f"{report_type}_report_title",
                f"{report_type}_field_mapping",
            )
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
