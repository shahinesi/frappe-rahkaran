"""Configurable, idempotent synchronization from verified Rahkaran report sections."""

import json
import re
import time

import frappe
from frappe import _
from frappe.utils import now_datetime

from frappe_rahkaran.reporting.report_client import read_report
from frappe_rahkaran.sync.dates import parse_report_date
from frappe_rahkaran.sync.exit_history import collect_exit_history, serialize_exit_history
from frappe_rahkaran.sync.mappings import (
    BRANCH_COST_CENTER_MAPPING_DEFAULTS,
    EMPLOYEE_REPORT_MAPPING_DEFAULTS,
    ORGANIZATION_REPORT_MAPPING_DEFAULTS,
)
from frappe_rahkaran.sync.organization import (
    build_organization_graph,
    link_organization_employees,
    persist_organization_graph,
    sync_employee_organization,
    sync_employment_types,
    sync_standard_departments_and_designations,
)

EMPLOYEE_FIELDS = {
    "employee_id",
    "employee_number",
    "national_id",
    "full_name",
    "first_name",
    "last_name",
    "mobile_no",
    "employee_status",
    "inactive_date",
    "date_of_joining",
    "date_of_birth",
    "gender",
    "gender_title",
    "employment_type",
    "employment_type_id",
    "department_id",
    "department_name",
    "designation_id",
    "designation_name",
    "manager_id",
}
SYNC_LOCK_KEY = "frappe_rahkaran:employee_sync"
ORGANIZATION_FIELDS = {
    "department_id",
    "department_name",
    "parent_department_id",
    "designation_id",
    "designation_name",
    "employee_id",
    "employee_number",
    "national_id",
    "full_name",
    "first_name",
    "last_name",
    "mobile_no",
    "employee_status",
    "date_of_joining",
    "date_of_birth",
    "gender",
    "employment_type",
    "manager_id",
    "node_key",
    "parent_key",
    "node_type",
    "department_code",
    "post_code",
    "post_title",
    "employee_grade_code",
    "employee_grade_title",
    "employee_group",
    "employment_date",
    "cost_center",
    "post_grade",
    "job_rank",
}
ORG_EMPLOYEE_FACTS = EMPLOYEE_FIELDS - {"employee_id"}
USER_NON_FAILURE_RESULTS = {
    "created_pending_password_setup",
    "created",
    "created_inactive",
    "updated",
    "updated_inactive",
    "unchanged",
    "linked_existing",
    "pending_activation",
    "pending_employee",
}
NATIONAL_ID_PATTERN = re.compile(r"^[0-9]{10}$")
EMAIL_DOMAIN_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$", re.I)
EMPLOYEE_EXTERNAL_ID = "custom_rahkaran_employee_id"
DEPARTMENT_EXTERNAL_ID = "custom_rahkaran_department_id"
DESIGNATION_EXTERNAL_ID = "custom_rahkaran_designation_id"
USER_MANAGED_FIELD = "custom_rahkaran_managed"
USER_DISABLED_BY_SYNC_FIELD = "custom_rahkaran_disabled_by_sync"
USER_MOBILE_MANAGED_FIELD = "custom_rahkaran_mobile_managed"
EMPLOYEE_MOBILE_MANAGED_FIELD = "custom_rahkaran_mobile_managed"
EMPLOYEE_GENDER_MANAGED_FIELD = "custom_rahkaran_gender_managed"
EMPLOYEE_BIRTH_DATE_MANAGED_FIELD = "custom_rahkaran_birth_date_managed"


def _setting(settings, fieldname, default=None):
    return getattr(settings, fieldname, default)


def _json_object(value, label):
    try:
        result = json.loads(value or "{}")
    except (TypeError, ValueError):
        frappe.throw(_("{0} must contain valid JSON.").format(label))
    if not isinstance(result, dict):
        frappe.throw(_("{0} must be a JSON object.").format(label))
    return result


def _json_values(value, label):
    try:
        result = json.loads(value or "[]")
    except (TypeError, ValueError):
        frappe.throw(_("{0} must contain a JSON array.").format(label))
    if not isinstance(result, list) or any(not isinstance(item, str) for item in result):
        frappe.throw(_("{0} must contain a JSON array of strings.").format(label))
    return {item.strip().casefold() for item in result if item.strip()}


def _identifier(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return ""


def _employee_log_identity(values):
    """Keep only the explicitly permitted employee code and display name in detail logs."""
    code = values.get("employee_number")
    name = values.get("full_name") or " ".join(
        part for part in (values.get("first_name"), values.get("last_name")) if part
    )
    return {
        "employee_code": str(code).strip()[:140] if isinstance(code, (str, int)) else "",
        "employee_name": str(name).replace("\r", " ").replace("\n", " ").strip()[:140]
        if name
        else "",
    }


def _safe_source_value(field, value):
    """Return only explicitly safe scalar report values; redact every identifier by default."""
    normalized = re.sub(r"[^a-z0-9]", "", str(field or "").lower())
    safe_fields = {
        "employeestatus",
        "employeestatustitle",
        "status",
        "statustitle",
        "dateofjoining",
        "employmentdate",
        "nodetype",
        "nodekey",
        "parentkey",
        "departmentcode",
        "postcode",
    }
    if normalized not in safe_fields:
        return "[redacted]" if value not in (None, "") else ""
    if isinstance(value, (str, int, float, bool)):
        text = str(value).replace("\r", " ").replace("\n", " ").strip()
        digits = re.sub(r"\D", "", text)
        if 9 <= len(digits) <= 15 and len(digits) / max(len(text), 1) >= 0.7:
            return "[redacted]"
        return text[:120]
    return ""


def _record_employee_issue(
    details,
    values,
    *,
    stage,
    field,
    reason,
    severity="Error",
    result="Skipped",
    action,
    source="Employee Report",
    source_value=None,
    reason_detail=None,
):
    safe_reason = _(reason)
    if reason_detail:
        safe_reason = _("{0}: {1}").format(safe_reason, _(reason_detail))
    details.append(
        {
            # Select values are persisted in their canonical English form; Frappe
            # translates the option labels at render time.
            "source": (
                source
                if source in {"Employee Report", "Organization Report"}
                else "Employee Report"
            ),
            "stage": _(stage),
            "field": field,
            **_employee_log_identity(values),
            "source_value": _safe_source_value(field, source_value),
            "safe_reason": safe_reason,
            "severity": severity,
            "result": result,
            "action": _(action),
        }
    )


def _organization_issue_details(issues):
    details = []
    for issue in issues:
        values = {
            "employee_number": issue.get("employee_code"),
            "full_name": issue.get("employee_name"),
        }
        detail = issue.get("detail")
        _record_employee_issue(
            details,
            values,
            source="Organization Report",
            stage=f"{issue['stage']} Sync",
            field=issue["field"],
            source_value=issue.get("source_value"),
            reason=issue["reason"],
            reason_detail=_safe_exception_detail(ValueError(detail), values) if detail else None,
            action="Review the source and standard HR record, then rerun synchronization.",
        )
    return details


def _record_user_issue(details, values, user_result, reason_detail=None):
    issues = {
        "no_national_id": (
            "national_id",
            "National ID is missing; the User was not created.",
            "Warning",
            "Correct the source mapping, then rerun synchronization.",
        ),
        "invalid_national_id": (
            "national_id",
            "National ID is invalid; the User was not created.",
            "Warning",
            "Correct the national ID source, then rerun synchronization.",
        ),
        "user_identity_conflict": (
            "user",
            "The target User identity conflicts with an existing account.",
            "Warning",
            "Resolve the User identity issue, then rerun synchronization.",
        ),
        "user_email_conflict": (
            "user",
            "The configured User email is already assigned to another account.",
            "Warning",
            "Review the User email identity, then rerun synchronization.",
        ),
        "privileged_user_not_managed": (
            "user",
            "A privileged account cannot be managed by employee synchronization.",
            "Warning",
            "Review the existing account manually.",
        ),
        "user_name_missing": (
            "user",
            "A User display name is missing.",
            "Warning",
            "Correct the employee name mapping, then rerun synchronization.",
        ),
        "user_sync_failed": (
            "user",
            "Frappe could not create or update the User.",
            "Error",
            "Review the User account and rerun synchronization to retry safely.",
        ),
        "pending_employee_link": (
            "employee",
            "The User is kept disabled until its Employee record can be synchronized.",
            "Warning",
            "Resolve the Employee data issue, then rerun synchronization.",
        ),
        "mobile_conflict": (
            "mobile_no",
            "The source mobile number belongs to another User; this User was kept without it.",
            "Warning",
            "Review the duplicate mobile number before enabling OTP Login for this User.",
        ),
    }
    issue = issues.get(user_result)
    if not issue:
        return None
    field, reason, severity, action = issue
    _record_employee_issue(
        details,
        values,
        stage="User Processing",
        field=field,
        reason=reason,
        severity=severity,
        result="Partial",
        action=action,
        reason_detail=reason_detail if user_result == "user_sync_failed" else None,
        source_value=(
            values.get("mobile_no") if field == "mobile_no" else values.get("national_id")
        ),
    )
    return _(reason)


def _upsert_pending_employee_user(values, settings, dry_run, counts, *, force_inactive=False):
    """Keep a resolvable User identity without enabling or granting Employee access."""
    national_id = values.get("national_id")
    if national_id in (None, ""):
        counts["users_failed"] += 1
        safe_warning = _record_user_issue(counts["item_errors"], values, "no_national_id")
        if safe_warning:
            counts["warnings"].add(safe_warning)
        return

    full_name = values.get("full_name") or " ".join(
        part for part in (values.get("first_name"), values.get("last_name")) if part
    )
    # Preserve the current account state when Employee validation fails. A
    # pending HR record must not disable an already-enabled managed account.
    existing_user = _find_one("User", {"username": national_id}, "User")
    # Historical exits without an Employee must not create disabled accounts.
    # An existing managed account still follows the explicit source exit status.
    if values.get("status") == "Inactive":
        if not existing_user:
            return
        force_inactive = True
    pending_status = (
        "Active"
        if (
            existing_user
            and frappe.db.get_value("User", existing_user, "enabled")
            and not force_inactive
        )
        else "Inactive"
    )
    try:
        user_name, user_result = _upsert_user_isolated(
            national_id,
            str(full_name),
            values.get("mobile_no"),
            pending_status,
            settings,
            dry_run,
        )
    except Exception as exc:
        user_name, user_result = None, "user_sync_failed"
        reason_detail = _safe_exception_detail(exc, values)
    else:
        reason_detail = None

    if user_result not in USER_NON_FAILURE_RESULTS:
        counts["users_failed"] += 1

    if user_result in ("created_inactive",):
        counts["users_created"] += 1
        counts["users_inactive"] += 1
    elif user_result == "updated_inactive":
        counts["users_updated"] += 1
        counts["users_inactive"] += 1
    elif user_result == "unchanged":
        counts["users_unchanged"] += 1
    elif user_result == "linked_existing":
        counts["users_linked_existing"] += 1
    elif user_result not in ("pending_activation", "pending_employee"):
        safe_warning = _record_user_issue(
            counts["item_errors"], values, user_result, reason_detail=reason_detail
        )
        if safe_warning:
            counts["warnings"].add(safe_warning)

    if user_name:
        if user_result != "linked_existing":
            _record_mobile_conflict(values, user_name, values.get("mobile_no"), counts)
        if (
            values.get("status") != "Inactive"
            and user_result != "linked_existing"
            and "Rahkaran Employee" in set(frappe.get_roles(user_name))
        ):
            frappe.db.savepoint("rahkaran_pending_user_role")
            try:
                frappe.get_doc("User", user_name).remove_roles("Rahkaran Employee")
            except Exception as exc:
                frappe.db.rollback(save_point="rahkaran_pending_user_role")
                counts["users_failed"] += 1
                counts["warnings"].add(_safe_error(exc))
                _record_user_issue(
                    counts["item_errors"],
                    values,
                    "user_sync_failed",
                    reason_detail=_safe_exception_detail(exc, values),
                )
        counts["users_pending_employee"] += 1
        _record_user_issue(counts["item_errors"], values, "pending_employee_link")


def _read_section(settings, report_type):
    path = (_setting(settings, f"{report_type}_report_path") or "").strip()
    title = (_setting(settings, f"{report_type}_report_title") or "").strip()
    if not path:
        frappe.throw(_("Configure the {0} report path first.").format(report_type))
    sections = read_report(path)
    if not isinstance(sections, list):
        frappe.throw(_("The {0} report response is invalid.").format(report_type))
    matched = [section for section in sections if section.get("title") == title]
    if len(matched) == 1:
        section = matched[0]
    else:
        required_sources = (
            {"id", "fullName", "stateTitle"}
            if report_type == "employee"
            else {"NodeKey", "ParentKey", "NodeType", "EmployeeCode"}
        )
        candidates = [
            section
            for section in sections
            if isinstance(section, dict)
            and isinstance(section.get("columns"), list)
            and required_sources
            <= {
                column.get("name")
                for column in section["columns"]
                if isinstance(column, dict)
            }
        ]
        if len(candidates) != 1:
            frappe.throw(_("The {0} section was not found uniquely.").format(report_type))
        section = candidates[0]
        # A renamed section is accepted only when its required source columns
        # identify exactly one section in the live API response.
        settings.db_set(
            {
                f"{report_type}_report_title": section["title"],
                f"{report_type}_report_status": "Not Checked",
                f"{report_type}_report_validated_at": None,
            },
            update_modified=False,
        )
        settings.set(f"{report_type}_report_title", section["title"])
    if not isinstance(section.get("columns"), list) or not isinstance(section.get("rows"), list):
        frappe.throw(_("The {0} report section has an invalid shape.").format(report_type))
    return section


def _mapping(settings, report_type, allowed, columns, required=()):
    mapping = _json_object(
        _setting(settings, f"{report_type}_field_mapping"),
        _("{0} Field Mapping").format(report_type.title()),
    )
    if set(mapping) - allowed:
        frappe.throw(_("The {0} mapping contains an unsupported target.").format(report_type))
    available = {column.get("name") for column in columns if isinstance(column, dict)}
    defaults = (
        EMPLOYEE_REPORT_MAPPING_DEFAULTS
        if report_type == "employee"
        else ORGANIZATION_REPORT_MAPPING_DEFAULTS
    )
    # Fill standard verified defaults without overriding administrator choices.
    for target, source in defaults.items():
        if target not in mapping and source in available:
            mapping[target] = source
    for target, source in mapping.items():
        if not isinstance(source, str) or source not in available:
            if target == "inactive_date":
                # Exit dates were added by the expanded status report. A
                # deliberately configured older employee source may omit it.
                continue
            frappe.throw(
                _("The configured source for {0} is absent from the live report.").format(target)
            )
    missing = set(required) - mapping.keys()
    if missing:
        frappe.throw(_("Configure mappings for: {0}.").format(", ".join(sorted(missing))))
    return mapping


def _mapped(row, mapping):
    values = {}
    for target, source in mapping.items():
        value = row.get(source)
        values[target] = value.strip() if isinstance(value, str) else value
    return values


def _normalize_demographics(values, item_errors):
    """Normalize Rahkaran gender and Jalali birth date independently per row."""
    code = values.get("gender")
    title = values.get("gender_title")
    code_gender = None if isinstance(code, bool) else {
        1: "Male",
        "1": "Male",
        2: "Female",
        "2": "Female",
        "Male": "Male",
        "Female": "Female",
    }.get(code)
    title_gender = {"مذکر": "Male", "مؤنث": "Female"}.get(
        str(title).strip() if title not in (None, "") else ""
    )

    if code not in (None, "") and not code_gender:
        _record_employee_issue(
            item_errors,
            values,
            stage="Demographic Validation",
            field="gender",
            source_value=code,
            reason="Rahkaran gender code is invalid.",
            severity="Warning",
            result="Partial",
            action="Correct the gender value in Rahkaran, then rerun synchronization.",
        )
    if title not in (None, "") and not title_gender:
        _record_employee_issue(
            item_errors,
            values,
            stage="Demographic Validation",
            field="gender_title",
            source_value=title,
            reason="Rahkaran gender title is invalid.",
            severity="Warning",
            result="Partial",
            action="Correct the gender title in Rahkaran, then rerun synchronization.",
        )
    if code_gender and title_gender and code_gender != title_gender:
        _record_employee_issue(
            item_errors,
            values,
            stage="Demographic Validation",
            field="gender",
            reason="Rahkaran gender code and title do not match.",
            severity="Warning",
            result="Partial",
            action="Correct the gender code and title in Rahkaran, then rerun synchronization.",
        )
        values["gender"] = None
    else:
        values["gender"] = code_gender or title_gender

    raw_birth_date = values.get("date_of_birth")
    try:
        values["date_of_birth"] = parse_report_date(raw_birth_date)
    except (TypeError, ValueError):
        values["date_of_birth"] = None
        _record_employee_issue(
            item_errors,
            values,
            stage="Demographic Validation",
            field="date_of_birth",
            source_value=raw_birth_date,
            reason="Rahkaran birth date is invalid.",
            severity="Warning",
            result="Partial",
            action="Correct the Jalali birth date in Rahkaran, then rerun synchronization.",
        )
    if raw_birth_date in (None, ""):
        _record_employee_issue(
            item_errors,
            values,
            stage="Demographic Validation",
            field="date_of_birth",
            reason="Rahkaran birth date is empty.",
            severity="Warning",
            result="Partial",
            action="Provide a valid birth date in Rahkaran, then rerun synchronization.",
        )
    if code in (None, ""):
        _record_employee_issue(
            item_errors,
            values,
            stage="Demographic Validation",
            field="gender",
            reason="Rahkaran gender code is empty.",
            severity="Warning",
            result="Partial",
            action="Provide a gender code in Rahkaran, then rerun synchronization.",
        )
    if title in (None, ""):
        _record_employee_issue(
            item_errors,
            values,
            stage="Demographic Validation",
            field="gender_title",
            reason="Rahkaran gender title is empty.",
            severity="Warning",
            result="Partial",
            action="Provide a gender title in Rahkaran, then rerun synchronization.",
        )


def _normalize_organization_rows(rows, mapping):
    """Keep the source row intact and expose configured columns under contract keys."""
    aliases = {
        "node_key": "NodeKey",
        "parent_key": "ParentKey",
        "node_type": "NodeType",
        "department_code": "DepartmentCode",
        "department_name": "DepartmentTitle",
        "post_code": "PostCode",
        "post_title": "PostTitle",
        "employee_number": "EmployeeCode",
        "full_name": "EmployeeName",
        "designation_name": "JobTitle",
        "employee_grade_code": "JobGroupCode",
        "employee_grade_title": "JobGroupTitle",
        "employee_group": "JobClassTitle",
        "employment_date": "EmploymentDate",
        "cost_center": "CostCenterTitle",
        "post_grade": "PostGrade",
        "job_rank": "JobRank",
    }
    normalized = []
    for row in rows:
        values = dict(row)
        for target, canonical in aliases.items():
            source = mapping.get(target)
            if source:
                values[canonical] = row.get(source)
        normalized.append(values)
    return normalized


def _find_one(doctype, filters, label):
    names = frappe.get_all(doctype, filters=filters, pluck="name", limit=2)
    if len(names) > 1:
        frappe.throw(_("More than one {0} matches the Rahkaran identifier.").format(label))
    return names[0] if names else None


def _upsert_named(
    doctype, external_field, external_id, title_field, title, extras, name_filters, dry_run
):
    if not external_id or not title:
        return "skipped"
    name = _find_one(doctype, {external_field: external_id}, doctype)
    if not name:
        name = _find_one(doctype, name_filters, doctype)
        if name and frappe.db.get_value(doctype, name, external_field):
            frappe.throw(
                _("The {0} name is already assigned to another Rahkaran identifier.").format(
                    doctype
                )
            )
    data = {title_field: title, external_field: external_id, **extras}
    if dry_run:
        return "updated" if name else "created"
    if name:
        doc = frappe.get_doc(doctype, name)
        for fieldname, value in data.items():
            if value is not None:
                setattr(doc, fieldname, value)
        doc.save(ignore_permissions=True)
        return "updated"
    frappe.get_doc({"doctype": doctype, **data}).insert(ignore_permissions=True)
    return "created"


def _upsert_organization(settings, section, mapping, dry_run):
    rows = section["rows"]
    maximum = int(_setting(settings, "max_rows", 20000) or 20000)
    if len(rows) >= maximum:
        frappe.throw(_("The organization report reached its row limit and may be truncated."))

    result = {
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
    departments, designation_names, parent_ids = {}, {}, set()
    facts, ambiguous = {}, set()

    for row in rows:
        values = _mapped(row, mapping)
        department_id = _identifier(values.get("department_id"))
        department_name = values.get("department_name")
        parent_id = _identifier(values.get("parent_department_id"))
        if department_id and department_name:
            current = (department_name, parent_id)
            if department_id in departments and departments[department_id] != current:
                frappe.throw(_("The organization report has conflicting Department identifiers."))
            departments[department_id] = current
            if parent_id:
                parent_ids.add(parent_id)

        designation_id = _identifier(values.get("designation_id"))
        designation_name = values.get("designation_name")
        if designation_id and designation_name:
            if (
                designation_id in designation_names
                and designation_names[designation_id] != designation_name
            ):
                frappe.throw(_("The organization report has conflicting Designation identifiers."))
            designation_names[designation_id] = designation_name

        employee_id = _identifier(values.get("employee_id"))
        if employee_id:
            employee_values = {
                key: value
                for key, value in values.items()
                if key in ORG_EMPLOYEE_FACTS and value not in (None, "")
            }
            if employee_id not in facts:
                facts[employee_id] = employee_values
            else:
                for key, value in employee_values.items():
                    if facts[employee_id].get(key) not in (None, "", value):
                        ambiguous.add(employee_id)
                    else:
                        facts[employee_id][key] = value

    for department_id in departments:
        current, visited = department_id, set()
        while current and current in departments:
            if current in visited:
                frappe.throw(_("The organization report contains a Department cycle."))
            visited.add(current)
            current = departments[current][1]

    company = _setting(settings, "default_company")
    if departments and (not company or not frappe.db.exists("Company", company)):
        frappe.throw(_("Select the existing Company before synchronizing Departments."))

    pending = dict(departments)
    while pending:
        progress = False
        for department_id, (department_name, parent_id) in list(pending.items()):
            parent_name = None
            if parent_id:
                parent_name = frappe.db.get_value(
                    "Department", {DEPARTMENT_EXTERNAL_ID: parent_id}, "name"
                )
                if not parent_name and parent_id in pending:
                    continue
                if not parent_name:
                    result["organization_skipped"] += 1
                    result["warnings"].append(_("Unresolved Department parent; child skipped"))
                    pending.pop(department_id)
                    progress = True
                    continue
            try:
                status = _upsert_named(
                    "Department",
                    DEPARTMENT_EXTERNAL_ID,
                    department_id,
                    "department_name",
                    department_name,
                    {
                        "company": company,
                        "parent_department": parent_name,
                        "is_group": int(department_id in parent_ids),
                    },
                    {"department_name": department_name, "company": company},
                    dry_run,
                )
                if status == "created":
                    result["departments_created"] += 1
                elif status == "updated":
                    result["departments_updated"] += 1
            except Exception:
                result["organization_skipped"] += 1
                result["warnings"].append(_("A Department failed ERPNext validation"))
            pending.pop(department_id)
            progress = True
        if not progress:
            frappe.throw(_("Department parent relationships could not be resolved."))

    for designation_id, designation_name in designation_names.items():
        try:
            status = _upsert_named(
                "Designation",
                DESIGNATION_EXTERNAL_ID,
                designation_id,
                "designation_name",
                designation_name,
                {},
                {"designation_name": designation_name},
                dry_run,
            )
            if status == "created":
                result["designations_created"] += 1
            elif status == "updated":
                result["designations_updated"] += 1
        except Exception:
            result["organization_skipped"] += 1
            result["warnings"].append(_("A Designation failed ERPNext validation"))

    result["employee_facts"] = facts
    result["ambiguous_employee_facts"] = ambiguous
    result["department_ids"] = set(departments)
    result["designation_ids"] = set(designation_names)
    return result


def _merge_org_facts(values, facts, ambiguous):
    # Join only the two verified textual personnel-code columns. The Rahkaran
    # record id remains the stable external identity for Employee upserts.
    employee_code = values.get("employee_number")
    if not isinstance(employee_code, str) or not employee_code.strip():
        return True
    employee_code = employee_code.strip()
    if employee_code in ambiguous:
        return False
    for fieldname, value in facts.get(employee_code, {}).items():
        if value in (None, ""):
            continue
        if values.get(fieldname) not in (None, "", value):
            return False
        values[fieldname] = value
    return True


def _status(value, active, inactive):
    if value is None:
        return None
    status = str(value).strip().casefold()
    if status in active:
        return "Active"
    if status in inactive:
        return "Inactive"
    return None


def _employee_values(
    values, settings, status, dry_run=False, organization=None, designation_issues=None
):
    first_name = values.get("first_name")
    if not first_name and values.get("full_name"):
        # Keep the whole name when the report does not supply explicit name parts.
        first_name = str(values["full_name"]).strip()
    if not first_name:
        return None

    company = _setting(settings, "default_company")
    if not company or not frappe.db.exists("Company", company):
        frappe.throw(_("Select the existing Company before synchronizing Employees."))

    data = {"first_name": str(first_name).strip(), "company": company, "status": status}
    if values.get("last_name"):
        data["last_name"] = str(values["last_name"]).strip()

    for fieldname in (
        "employee_number",
        "date_of_joining",
        "date_of_birth",
        "gender",
        "employment_type",
    ):
        value = values.get(fieldname)
        if value in (None, ""):
            continue
        if fieldname in ("date_of_joining", "date_of_birth"):
            try:
                value = parse_report_date(value)
            except (TypeError, ValueError):
                frappe.throw(_("Mapped {0} is not a valid report date.").format(fieldname))
        data[fieldname] = value

    if status == "Inactive" and values.get("inactive_date"):
        data["relieving_date"] = values["inactive_date"]

    if data.get("gender"):
        data[EMPLOYEE_GENDER_MANAGED_FIELD] = 1
    if data.get("date_of_birth"):
        data[EMPLOYEE_BIRTH_DATE_MANAGED_FIELD] = 1

    employee_code = values.get("employee_number")
    employee_code = employee_code.strip() if isinstance(employee_code, str) else None
    organization_codes = (organization or {}).get("designation_employee_codes", set())
    organization_designation = (organization or {}).get(
        "employee_designations_by_code", {}
    ).get(employee_code)
    use_organization_designation = employee_code in organization_codes

    for fieldname, doctype, id_field, title_field in (
        ("department", "Department", DEPARTMENT_EXTERNAL_ID, "department_name"),
        ("designation", "Designation", DESIGNATION_EXTERNAL_ID, "designation_name"),
    ):
        # OrganizationalPostJobs.JobTitle is authoritative for employees present
        # in that report. Bypass ActiveEmployees' potentially stale title/ID
        # before validation; the organization sync provides the standard link.
        if fieldname == "designation" and use_organization_designation:
            if organization_designation:
                data["designation"] = organization_designation
            continue

        external_id = _identifier(values.get(f"{fieldname}_id"))
        title = values.get(f"{fieldname}_name")
        if external_id:
            linked_name = frappe.db.get_value(doctype, {id_field: external_id}, "name")
            if not linked_name and dry_run and organization:
                planned = organization.get(
                    "department_ids" if doctype == "Department" else "designation_ids", set()
                )
                if external_id in planned:
                    linked_name = f"DRY-RUN-{doctype}"
            if linked_name:
                data[fieldname] = linked_name
                continue
            if fieldname != "designation":
                frappe.throw(_("Mapped {0} identifier has not been synchronized.").format(doctype))

        if title:
            names = frappe.get_all(doctype, filters={title_field: title}, pluck="name", limit=2)
            if not names and dry_run and organization:
                planned_rows = (
                    organization.get("department_ids", set())
                    if doctype == "Department"
                    else organization.get("designation_ids", set())
                )
                if planned_rows:
                    names = [f"DRY-RUN-{doctype}"]
            if len(names) != 1:
                if fieldname == "designation" and designation_issues is not None:
                    designation_issues.append(
                        {
                            "reason": _("Mapped {0} name is missing or ambiguous.").format(
                                doctype
                            ),
                            "source_value": title,
                        }
                    )
                    continue
                frappe.throw(_("Mapped {0} name is missing or ambiguous.").format(doctype))
            data[fieldname] = names[0]
        elif fieldname == "designation" and designation_issues is not None:
            designation_issues.append(
                {
                    "reason": _("Mapped {0} name is missing or ambiguous.").format(doctype),
                    "source_value": title,
                }
            )

    employment_type = values.get("employment_type")
    if employment_type and not frappe.db.exists("Employment Type", employment_type):
        planned = (organization or {}).get("employment_type_names", set())
        if not (dry_run and employment_type in planned):
            frappe.throw(_("Mapped Employment Type does not exist."))
    return data


def _user_identity(national_id, settings):
    # Numeric JSON values may have lost a leading zero; accept only textual national IDs.
    if not isinstance(national_id, str) or not NATIONAL_ID_PATTERN.fullmatch(national_id):
        return None, None
    domain = (_setting(settings, "email_domain", "") or "").strip().lower()
    if not EMAIL_DOMAIN_PATTERN.fullmatch(domain) or ".." in domain:
        frappe.throw(_("The configured email domain is invalid."))
    return national_id, f"{national_id}@{domain}"


def _managed_user(user_name):
    return bool(frappe.db.get_value("User", user_name, USER_MANAGED_FIELD))


def _save_user_from_sync(doc):
    """Save a User while marking enabled-state changes as integration-owned."""
    was_enabled = frappe.db.get_value("User", doc.name, "enabled")
    previous = getattr(frappe.flags, "rahkaran_user_sync", False)
    previous_mobile = getattr(frappe.flags, "rahkaran_mobile_sync", False)
    frappe.flags.rahkaran_user_sync = True
    frappe.flags.rahkaran_mobile_sync = True
    try:
        doc.save(ignore_permissions=True)
        if was_enabled and not doc.enabled:
            # clear_sessions commits internally. Preserve the row savepoints.
            user_name = doc.name
            frappe.db.after_commit.add(lambda: _clear_disabled_user_sessions(user_name))
    finally:
        frappe.flags.rahkaran_user_sync = previous
        frappe.flags.rahkaran_mobile_sync = previous_mobile


def _clear_disabled_user_sessions(user_name):
    from frappe.sessions import clear_sessions

    if frappe.db.get_value("User", user_name, "enabled") == 0:
        clear_sessions(user=user_name, force=True)


def _save_employee_from_sync(doc, values):
    """Persist only mapped Employee fields, avoiding unrelated HR validation."""
    previous = getattr(frappe.flags, "rahkaran_mobile_sync", False)
    frappe.flags.rahkaran_mobile_sync = True
    try:
        if values:
            frappe.db.set_value("Employee", doc.name, values, update_modified=True)
    finally:
        frappe.flags.rahkaran_mobile_sync = previous


def _insert_employee_from_sync(doc):
    """Insert an Employee without treating the source mobile as a manual edit."""
    previous = getattr(frappe.flags, "rahkaran_mobile_sync", False)
    frappe.flags.rahkaran_mobile_sync = True
    try:
        doc.insert(ignore_permissions=True, ignore_mandatory=True)
    finally:
        frappe.flags.rahkaran_mobile_sync = previous


def _apply_source_mobile(doc, fieldname, marker_field, source_value):
    """Update an empty or integration-owned phone, preserving manual values."""
    if not isinstance(source_value, str) or not source_value.strip():
        return False
    source_value = source_value.strip()
    current = doc.get(fieldname)
    managed = bool(doc.get(marker_field))
    is_new = doc.is_new()
    if current and not managed and current != source_value:
        return False
    changed = current != source_value
    if changed:
        doc.set(fieldname, source_value)
    if is_new or not current or current == source_value:
        if not managed:
            doc.set(marker_field, 1)
            changed = True
    return changed


def _employee_value_matches(fieldname, current, expected):
    """Compare ERPNext Date values with canonical API date strings."""
    if fieldname in {"date_of_joining", "date_of_birth", "relieving_date"}:
        try:
            return parse_report_date(current) == parse_report_date(expected)
        except (TypeError, ValueError):
            return False
    return current == expected


def _preserve_manual_demographics(data, employee):
    """Keep manually maintained values; allow sync-owned and legacy placeholders."""
    for fieldname, marker in (
        ("gender", EMPLOYEE_GENDER_MANAGED_FIELD),
        ("date_of_birth", EMPLOYEE_BIRTH_DATE_MANAGED_FIELD),
    ):
        if fieldname not in data:
            continue
        current = employee.get(fieldname)
        managed = bool(employee.get(marker))
        legacy_placeholder = (
            fieldname == "date_of_birth"
            and _employee_value_matches(fieldname, current, "2021-03-21")
        ) or (
            fieldname == "gender"
            and employee.get("gender") == "Male"
            and _employee_value_matches(
                "date_of_birth", employee.get("date_of_birth"), "2021-03-21"
            )
        )
        if current in (None, "") or managed or legacy_placeholder:
            data[marker] = 1
        else:
            # A matching manually entered value remains manual so later source
            # changes do not silently override an administrator's decision.
            data.pop(fieldname)
            data.pop(marker, None)


def _user_mobile_conflict(mobile, user_name=None):
    """User.mobile_no is unique in Frappe; never let a duplicate phone reject the User."""
    if not isinstance(mobile, str) or not mobile.strip():
        return False
    filters = {"mobile_no": mobile.strip()}
    if user_name:
        filters["name"] = ["!=", user_name]
    return bool(frappe.db.exists("User", filters))


def _record_mobile_conflict(values, user_name, mobile, counts):
    if not mobile or not _user_mobile_conflict(mobile, user_name):
        return False
    if user_name and frappe.db.exists("User", user_name):
        user = frappe.get_doc("User", user_name)
        # A manually maintained phone remains authoritative; this source value
        # was not applied and does not affect that user's OTP readiness.
        if user.mobile_no and not user.get(USER_MOBILE_MANAGED_FIELD):
            return False
    counts["users_mobile_conflicts"] = counts.get("users_mobile_conflicts", 0) + 1
    _record_user_issue(counts["item_errors"], values, "mobile_conflict")
    return True


def clear_manual_user_managed_markers(doc, method=None):
    """Clear integration ownership when an administrator edits status or phone."""
    if (
        getattr(frappe.flags, "rahkaran_user_sync", False)
        or getattr(frappe.flags, "rahkaran_mobile_sync", False)
        or not doc.name
    ):
        return
    old = frappe.db.get_value("User", doc.name, ["enabled", "mobile_no"], as_dict=True)
    if not old:
        return
    if bool(old.enabled) != bool(doc.enabled) and doc.get(USER_DISABLED_BY_SYNC_FIELD):
        doc.set(USER_DISABLED_BY_SYNC_FIELD, 0)
    if (old.mobile_no or "") != (doc.mobile_no or "") and doc.get(USER_MOBILE_MANAGED_FIELD):
        doc.set(USER_MOBILE_MANAGED_FIELD, 0)


def _privileged_user(user_name):
    return user_name == "Administrator" or bool(
        {"System Manager", "Support Team"} & set(frappe.get_roles(user_name))
    )


def _upsert_user(national_id, full_name, mobile, status, settings, dry_run):
    username, email = _user_identity(national_id, settings)
    if not username:
        return None, "invalid_national_id"

    by_username = frappe.db.get_value("User", {"username": username}, "name")
    by_email = frappe.db.get_value("User", {"email": email}, "name")
    if by_username and by_email and by_username != by_email:
        return None, "user_identity_conflict"
    user_name = by_username or by_email
    if user_name and user_name != email:
        return None, "user_email_conflict"
    if user_name and _privileged_user(user_name):
        return None, "privileged_user_not_managed"
    if dry_run:
        if user_name:
            if not _managed_user(user_name):
                return user_name, "linked_existing"
            doc = frappe.get_doc("User", user_name)
            if status == "Active" and not doc.enabled:
                return (
                    (user_name, "updated")
                    if doc.get(USER_DISABLED_BY_SYNC_FIELD)
                    else (user_name, "pending_activation")
                )
            if status != "Active":
                return user_name, "updated" if doc.enabled else "unchanged"
            changed = bool(full_name and doc.full_name != full_name)
            if not _user_mobile_conflict(mobile, user_name):
                changed = (
                    _apply_source_mobile(doc, "mobile_no", USER_MOBILE_MANAGED_FIELD, mobile)
                    or changed
                )
            if status != "Active" and doc.enabled:
                changed = True
            return user_name, "updated" if changed else "unchanged"
        return email, "created" if status == "Active" else "created_inactive"

    active = status == "Active"
    can_send_welcome = bool(
        active and _setting(settings, "smtp_verified") and _setting(settings, "send_welcome_email")
    )
    if user_name:
        doc = frappe.get_doc("User", user_name)
        if doc.username != username or doc.email != email:
            return None, "user_identity_conflict"
        if not _managed_user(user_name):
            # Reuse an exact, non-privileged identity without taking control of its profile.
            return doc.name, "linked_existing"
        # Preserve the profile and roles when suspending access.
        if not active:
            if doc.enabled:
                doc.enabled = 0
                doc.set(USER_DISABLED_BY_SYNC_FIELD, 1)
                _save_user_from_sync(doc)
                return doc.name, "updated_inactive"
            return doc.name, "unchanged"
        changed = False
        if full_name and doc.full_name != full_name:
            doc.first_name = full_name
            # Employee's standard update_user hook may split a full source name
            # into first/middle/last fields. When the source provides only one
            # full_name, clear those derived parts before applying it again so
            # repeated syncs converge instead of appending stale name parts.
            doc.middle_name = ""
            doc.last_name = ""
            changed = True
        if doc.username != username:
            doc.username = username
            changed = True
        if not _user_mobile_conflict(mobile, user_name) and _apply_source_mobile(
            doc, "mobile_no", USER_MOBILE_MANAGED_FIELD, mobile
        ):
            changed = True
        # Re-enable only an account whose disabled state this integration owns.
        if not doc.enabled:
            if not doc.get(USER_DISABLED_BY_SYNC_FIELD):
                return doc.name, "pending_activation"
            doc.enabled = 1
            doc.set(USER_DISABLED_BY_SYNC_FIELD, 0)
            changed = True
        elif doc.get(USER_DISABLED_BY_SYNC_FIELD):
            doc.set(USER_DISABLED_BY_SYNC_FIELD, 0)
            changed = True
        if changed:
            _save_user_from_sync(doc)
            return doc.name, "updated"
        return doc.name, "unchanged"

    if not full_name:
        return None, "user_name_missing"
    doc = frappe.get_doc(
        {
            "doctype": "User",
            "email": email,
            "username": username,
            "first_name": full_name,
            "user_type": "System User",
            # OTP Login authenticates enabled System Users and does not require
            # a local password. Never send email unless explicitly configured.
            "enabled": int(active),
            USER_MANAGED_FIELD: 1,
            USER_DISABLED_BY_SYNC_FIELD: int(not active),
            "send_welcome_email": int(can_send_welcome),
        }
    )
    if not _user_mobile_conflict(mobile):
        _apply_source_mobile(doc, "mobile_no", USER_MOBILE_MANAGED_FIELD, mobile)
    _insert_user_from_sync(doc)
    if not active:
        return doc.name, "created_inactive"
    if not can_send_welcome:
        return doc.name, "created"
    return doc.name, "created_pending_password_setup"


def _insert_user_from_sync(doc):
    """Use Frappe's trusted import context for bulk User creation.

    Frappe throttles normal User creation after 60 accounts per minute. This
    server-side integration has already validated each identity and must not
    partially fail a large employee snapshot at that global threshold.
    """
    previous = getattr(frappe.flags, "in_import", None)
    frappe.flags.in_import = True
    try:
        doc.insert(ignore_permissions=True, ignore_mandatory=True)
    finally:
        if previous is None:
            try:
                del frappe.flags.in_import
            except AttributeError:
                pass
        else:
            frappe.flags.in_import = previous


def _link_employee_user(doc, user_name):
    """Set the validated Employee/User link without revalidating unrelated HR fields.

    ERPNext uses this targeted ``db_set`` pattern when linking users. It allows
    imported Employees with optional legacy fields (such as DOB or gender)
    blank to receive their valid User link, while the standard controller still
    applies Employee roles and profile details to the User.
    """
    doc.db_set("user_id", user_name, update_modified=True)
    doc.user_id = user_name
    doc.update_user()


def _upsert_user_isolated(national_id, full_name, mobile, status, settings, dry_run):
    """Keep a failed User insert/update from poisoning later sync records."""
    if dry_run:
        return _upsert_user(national_id, full_name, mobile, status, settings, True)

    frappe.db.savepoint("rahkaran_user_row")
    try:
        return _upsert_user(national_id, full_name, mobile, status, settings, False)
    except Exception:
        frappe.db.rollback(save_point="rahkaran_user_row")
        raise


def _safe_exception_detail(exc, values=None):
    """Return useful validation detail while removing credentials and personal IDs."""
    detail = " ".join(str(exc or "").split())
    values = values or {}
    for field in ("national_id", "mobile_no"):
        private_value = values.get(field)
        if private_value not in (None, ""):
            detail = detail.replace(str(private_value), _("[redacted]"))
    detail = re.sub(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", _("[redacted]"), detail)
    detail = re.sub(r"(?<!\d)(?:\d[\s-]*){9,}\d(?!\d)", _("[redacted]"), detail)
    detail = re.sub(r"(?i)(bearer\s+|token\s*[:=]\s*)\S+", r"\1" + _("[redacted]"), detail)
    detail = re.sub(
        r"(?i)(password|cookie|secret)\s*[:=]\s*[^\s,;]+",
        r"\1=" + _("[redacted]"),
        detail,
    )
    return detail[:300]


def _validate_manager_graph(rows):
    graph = {}
    for values in rows:
        employee_id = values["employee_id"]
        manager_id = _identifier(values.get("manager_id"))
        if employee_id in graph and graph[employee_id] != manager_id:
            frappe.throw(_("Conflicting manager IDs were mapped for one Employee."))
        graph[employee_id] = manager_id
    for employee_id in graph:
        current, visited = employee_id, set()
        while current and current in graph:
            if current in visited:
                frappe.throw(_("The source reporting structure contains a cycle."))
            visited.add(current)
            current = graph[current]
    return graph


def _sync_employees(settings, section, organization, dry_run):
    mapping = _mapping(
        settings, "employee", EMPLOYEE_FIELDS, section["columns"], required=("employee_id",)
    )
    if not (mapping.get("full_name") or mapping.get("first_name")):
        frappe.throw(_("Map full_name or first_name for the Employee report."))

    rows = section["rows"]
    maximum = int(_setting(settings, "max_rows", 20000) or 20000)
    if len(rows) >= maximum:
        frappe.throw(_("The Employee report reached its row limit and may be truncated."))
    active = _json_values(_setting(settings, "active_status_values"), _("Active Status Values"))
    inactive = _json_values(
        _setting(settings, "inactive_status_values"), _("Inactive Status Values")
    )
    if not active or active & inactive:
        frappe.throw(_("Active and inactive status mappings must be non-empty and distinct."))

    source_records = [(row, _mapped(row, mapping)) for row in rows]
    employment_types = sync_employment_types(
        rows,
        dry_run=dry_run,
        id_field=mapping.get("employment_type_id", "employmentTypeId"),
        title_field=mapping.get("employment_type", "employmentTypeTitle"),
        employee_code_field=mapping.get("employee_number", "employeeCode"),
        employee_name_field=mapping.get("full_name", "fullName"),
    )
    organization["employment_type_names"] = employment_types["employment_type_names"]
    canonical, warnings, item_errors = [], set(), []
    for issue in employment_types["issues"]:
        values = {
            "employee_number": issue.get("employee_code"),
            "full_name": issue.get("employee_name"),
        }
        _record_employee_issue(
            item_errors,
            values,
            source="Employee Report",
            stage="Employment Type Sync",
            field=issue.get("field") or "employment_type",
            source_value=issue.get("source_value"),
            reason=issue["reason"],
            reason_detail=(
                _safe_exception_detail(ValueError(issue["detail"]), values)
                if issue.get("detail")
                else None
            ),
            action="Review the Rahkaran employment type value, then rerun synchronization.",
        )
    snapshot_safe, seen = True, set()
    employees_missing_mobile = 0
    employees_missing_national_id = 0
    for _row, values in source_records:
        employees_missing_mobile += not bool(values.get("mobile_no"))
        employees_missing_national_id += not bool(values.get("national_id"))
        employee_id = _identifier(values.get("employee_id"))
        if not employee_id or employee_id in seen:
            snapshot_safe = False
            warnings.add(_("Missing or duplicate Rahkaran Employee ID"))
            _record_employee_issue(
                item_errors,
                values,
                stage="Input Validation",
                field="employee_id",
                reason=(
                    "Employee identifier is missing."
                    if not employee_id
                    else "Employee identifier is duplicated in the report."
                ),
                action="Correct the source identifier or mapping, then rerun synchronization.",
            )
            continue
        seen.add(employee_id)
        values["employee_id"] = employee_id
        if not _merge_org_facts(
            values, organization["employee_facts"], organization["ambiguous_employee_facts"]
        ):
            snapshot_safe = False
            warnings.add(_("Organization report has conflicting Employee facts"))
            _record_employee_issue(
                item_errors,
                values,
                stage="Organization Reconciliation",
                field="employee_number",
                reason="Organization report contains conflicting facts for this employee.",
                action="Review the employee code across both reports, then rerun synchronization.",
            )
            continue
        state = _status(values.get("employee_status"), active, inactive)
        if state is None:
            snapshot_safe = False
            warnings.add(_("Unknown or missing Employee status"))
            _record_employee_issue(
                item_errors,
                values,
                stage="Input Validation",
                field="employee_status",
                reason="Employee status is missing or unmapped.",
                source_value=values.get("employee_status"),
                action="Map the source status value in Settings, then rerun synchronization.",
            )
            continue
        values["status"] = state
        raw_inactive_date = values.get("inactive_date")
        values["inactive_date"] = None
        if state == "Inactive":
            if raw_inactive_date in (None, ""):
                _record_employee_issue(
                    item_errors,
                    values,
                    stage="Exit Date Validation",
                    field="inactive_date",
                    reason="تاریخ خروج برای کارمند غیرفعال در گزارش راهکاران خالی است.",
                    severity="Warning",
                    result="Partial",
                    action="تاریخ خروج را در راهکاران تکمیل کنید و همگام‌سازی را دوباره اجرا کنید.",
                )
            else:
                try:
                    values["inactive_date"] = parse_report_date(raw_inactive_date)
                except (TypeError, ValueError):
                    _record_employee_issue(
                        item_errors,
                        values,
                        stage="Exit Date Validation",
                        field="inactive_date",
                        source_value=raw_inactive_date,
                        reason="تاریخ خروج راهکاران معتبر نیست.",
                        severity="Warning",
                        result="Partial",
                        action=(
                            "تاریخ خروج را در راهکاران اصلاح کنید و همگام‌سازی را دوباره اجرا کنید."
                        ),
                    )
        _normalize_demographics(values, item_errors)
        canonical.append(values)

    manager_graph = _validate_manager_graph(canonical)
    values_by_employee_id = {row["employee_id"]: row for row in canonical}
    counts = {
        "employees_created": 0,
        "employees_updated": 0,
        "employees_unchanged": 0,
        "users_created": 0,
        "users_updated": 0,
        "users_failed": 0,
        "users_unchanged": 0,
        "users_linked_existing": 0,
        "users_pending_activation": 0,
        "users_pending_employee": 0,
        "users_mobile_conflicts": 0,
        "users_inactive": 0,
        "employment_types_created": employment_types["employment_types_created"],
        "employment_types_updated": employment_types["employment_types_updated"],
        "employees_missing_mobile": employees_missing_mobile,
        "employees_missing_national_id": employees_missing_national_id,
        "employees_missing_hire_date": sum(
            not bool(row.get("date_of_joining")) for row in canonical
        ),
        "organization_conflicts": 0,
        "records_skipped": len(rows) - len(canonical),
        "employees_deactivated": 0,
        "warnings": warnings,
        "item_errors": item_errors,
        "snapshot_safe": snapshot_safe,
    }
    employee_actions = {}
    snapshot_ids = {row["employee_id"] for row in canonical}

    for values in canonical:
        employee_id = values["employee_id"]
        existing_name = _find_one("Employee", {EMPLOYEE_EXTERNAL_ID: employee_id}, "Employee")
        if (
            values["status"] == "Inactive"
            and not existing_name
            and not values.get("date_of_joining")
        ):
            # The expanded report includes historical exits. Without a verified
            # joining date there is no Employee to create. Still reconcile an
            # existing managed User, without treating this as a failed hire.
            if values.get("national_id"):
                _upsert_pending_employee_user(values, settings, dry_run, counts)
            counts["records_skipped"] += 1
            counts["snapshot_safe"] = False
            continue
        employee_code = values.get("employee_number")
        employee_code = employee_code.strip() if isinstance(employee_code, str) else None
        designation_issue = organization.get(
            "employee_designation_issues_by_code", {}
        ).get(employee_code)
        if designation_issue:
            _record_employee_issue(
                item_errors,
                values,
                source="Organization Report",
                stage="Designation Mapping",
                field="designation",
                reason=designation_issue["reason"],
                source_value=designation_issue.get("source_value"),
                severity="Warning",
                result="Partial",
                action=(
                    "Correct or resolve the JobTitle for this EmployeeCode in "
                    "OrganizationalPostJobs, then rerun synchronization."
                ),
            )
            warnings.add(_("Some Employee Designations could not be resolved."))
        designation_mapping_issues = []
        try:
            if existing_name and values["status"] == "Inactive":
                data = {"status": "Inactive"}
                if values.get("inactive_date"):
                    data["relieving_date"] = values["inactive_date"]
            else:
                data = _employee_values(
                    values,
                    settings,
                    values["status"],
                    dry_run=dry_run,
                    organization=organization,
                    designation_issues=designation_mapping_issues,
                )
        except Exception as exc:
            _upsert_pending_employee_user(values, settings, dry_run, counts)
            counts["records_skipped"] += 1
            counts["snapshot_safe"] = False
            counts["warnings"].add(_safe_error(exc))
            _record_employee_issue(
                item_errors,
                values,
                stage="Employee Validation",
                field="employee",
                reason="Employee values failed validation.",
                reason_detail=_safe_exception_detail(exc, values),
                action="Review required Employee fields and mapping, then rerun synchronization.",
            )
            continue
        for mapping_issue in designation_mapping_issues:
            _record_employee_issue(
                item_errors,
                values,
                source="Employee Report",
                stage="Designation Mapping",
                field="designation",
                reason=mapping_issue["reason"],
                source_value=mapping_issue.get("source_value"),
                severity="Warning",
                result="Partial",
                action=(
                    "Resolve the Employee Report Designation title or its mapping, "
                    "then rerun synchronization."
                ),
            )
            warnings.add(_("Some Employee Designations could not be resolved."))
        if not existing_name and not data.get("date_of_joining"):
            _upsert_pending_employee_user(values, settings, dry_run, counts)
            counts["records_skipped"] += 1
            counts["snapshot_safe"] = False
            counts["warnings"].add(
                _("New Employee has no explicitly mapped verified date_of_joining")
            )
            _record_employee_issue(
                item_errors,
                values,
                stage="Employee Validation",
                field="date_of_joining",
                reason="A verified date of joining is required for a new Employee.",
                source_value=values.get("date_of_joining"),
                action="Map the verified hiring date, then rerun synchronization.",
            )
            continue

        national_id = values.get("national_id")
        mobile = values.get("mobile_no")
        full_name = values.get("full_name") or " ".join(
            part for part in (values.get("first_name"), values.get("last_name")) if part
        )
        if dry_run:
            if existing_name:
                current_employee = frappe.get_doc("Employee", existing_name)
                _preserve_manual_demographics(data, current_employee)
                employee_changed = any(
                    value not in (None, "")
                    and not _employee_value_matches(
                        fieldname, current_employee.get(fieldname), value
                    )
                    for fieldname, value in data.items()
                )
                employee_changed = employee_changed or (
                    current_employee.get(EMPLOYEE_EXTERNAL_ID) != employee_id
                )
                if values["status"] != "Inactive":
                    employee_changed = (
                        _apply_source_mobile(
                            current_employee,
                            "cell_number",
                            EMPLOYEE_MOBILE_MANAGED_FIELD,
                            values.get("mobile_no"),
                        )
                        or employee_changed
                    )
            else:
                employee_changed = False
            if national_id not in (None, ""):
                user_name, user_result = _upsert_user_isolated(
                    national_id, str(full_name), mobile, values["status"], settings, True
                )
                if user_result not in USER_NON_FAILURE_RESULTS:
                    counts["users_failed"] += 1
                if user_result in ("created", "created_inactive"):
                    counts["users_created"] += 1
                elif user_result == "updated":
                    counts["users_updated"] += 1
                elif user_result == "unchanged":
                    counts["users_unchanged"] += 1
                elif user_result == "linked_existing":
                    counts["users_linked_existing"] += 1
                elif user_result == "pending_activation":
                    counts["users_pending_activation"] += 1
                elif user_result not in ("no_national_id",):
                    safe_warning = _record_user_issue(item_errors, values, user_result)
                    if safe_warning:
                        counts["warnings"].add(safe_warning)
                if user_result != "linked_existing":
                    _record_mobile_conflict(values, user_name, mobile, counts)
            else:
                counts["warnings"].add(_record_user_issue(item_errors, values, "no_national_id"))
                counts["users_failed"] += 1
            if not existing_name:
                counts["employees_created"] += 1
            elif employee_changed:
                counts["employees_updated"] += 1
            else:
                counts["employees_unchanged"] += 1
            continue

        if existing_name:
            doc = frappe.get_doc("Employee", existing_name)
        else:
            if not _setting(settings, "default_company"):
                _upsert_pending_employee_user(values, settings, dry_run, counts)
                counts["records_skipped"] += 1
                counts["snapshot_safe"] = False
                counts["warnings"].add(_("Company is not configured"))
                _record_employee_issue(
                    item_errors,
                    values,
                    stage="Employee Upsert",
                    field="company",
                    reason="Default Company is not configured.",
                    action="Select the Company in Settings, then rerun synchronization.",
                )
                continue
            doc = frappe.get_doc({"doctype": "Employee", **data, EMPLOYEE_EXTERNAL_ID: employee_id})

        if existing_name:
            _preserve_manual_demographics(data, doc)

        employee_changed = not existing_name
        changed_values = {}
        for fieldname, value in data.items():
            if value not in (None, ""):
                if not _employee_value_matches(fieldname, doc.get(fieldname), value):
                    employee_changed = True
                    changed_values[fieldname] = value
                setattr(doc, fieldname, value)
        if existing_name and any(field in changed_values for field in ("first_name", "last_name")):
            changed_values["employee_name"] = " ".join(
                part
                for part in (doc.get("first_name"), doc.get("middle_name"), doc.get("last_name"))
                if part
            )
        mobile_changed = values["status"] != "Inactive" and _apply_source_mobile(
            doc,
            "cell_number",
            EMPLOYEE_MOBILE_MANAGED_FIELD,
            values.get("mobile_no"),
        )
        if mobile_changed:
            changed_values["cell_number"] = doc.cell_number
            changed_values[EMPLOYEE_MOBILE_MANAGED_FIELD] = doc.get(
                EMPLOYEE_MOBILE_MANAGED_FIELD
            )
            employee_changed = True
        if doc.get(EMPLOYEE_EXTERNAL_ID) != employee_id:
            employee_changed = True
            changed_values[EMPLOYEE_EXTERNAL_ID] = employee_id
        setattr(doc, EMPLOYEE_EXTERNAL_ID, employee_id)

        employee_action = "created" if not existing_name else "unchanged"
        if employee_changed:
            frappe.db.savepoint("rahkaran_employee_row")
            try:
                if existing_name:
                    _save_employee_from_sync(doc, changed_values)
                    employee_action = "updated"
                    counts["employees_updated"] += 1
                else:
                    # Do not invent Gender or Date of Birth for mandatory HRMS fields.
                    _insert_employee_from_sync(doc)
                    counts["employees_created"] += 1
            except Exception as exc:
                frappe.db.rollback(save_point="rahkaran_employee_row")
                _upsert_pending_employee_user(values, settings, dry_run, counts)
                counts["records_skipped"] += 1
                counts["snapshot_safe"] = False
                counts["warnings"].add(_safe_error(exc))
                _record_employee_issue(
                    item_errors,
                    values,
                    stage="Employee Upsert",
                    field="employee",
                    reason="ERPNext rejected the Employee create or update.",
                    reason_detail=_safe_exception_detail(exc, values),
                    action="Review Employee requirements, then rerun synchronization.",
                )
                continue
        else:
            counts["employees_unchanged"] += 1
        employee_actions[employee_id] = employee_action

        # Create/update a User only after Employee persistence succeeds. This
        # avoids sending a welcome message for a rejected Employee row.
        user_name, user_result = None, "no_national_id"
        user_error_detail = None
        if national_id not in (None, ""):
            try:
                user_name, user_result = _upsert_user_isolated(
                    national_id, str(full_name), mobile, values["status"], settings, False
                )
            except Exception as exc:
                counts["warnings"].add(_safe_error(exc))
                user_result = "user_sync_failed"
                user_error_detail = _safe_exception_detail(exc, values)
        else:
            counts["warnings"].add(_record_user_issue(item_errors, values, "no_national_id"))

        if user_result not in USER_NON_FAILURE_RESULTS:
            counts["users_failed"] += 1
            if user_result in ("no_national_id", "user_sync_failed"):
                counts["records_skipped"] += 1

        if user_result == "created_pending_password_setup":
            counts["users_created"] += 1
            counts["users_pending_activation"] += 1
        elif user_result == "created":
            counts["users_created"] += 1
        elif user_result == "created_inactive":
            counts["users_created"] += 1
            counts["users_inactive"] += 1
        elif user_result == "updated":
            counts["users_updated"] += 1
        elif user_result == "unchanged":
            counts["users_unchanged"] += 1
        elif user_result == "updated_inactive":
            counts["users_updated"] += 1
            counts["users_inactive"] += 1
        elif user_result == "linked_existing":
            counts["users_linked_existing"] += 1
        elif user_result == "pending_activation":
            counts["users_pending_activation"] += 1
        elif user_result not in ("no_national_id", "user_sync_failed"):
            counts["records_skipped"] += 1
            safe_warning = _record_user_issue(
                item_errors, values, user_result, reason_detail=user_error_detail
            )
            if safe_warning:
                counts["warnings"].add(safe_warning)

        if national_id and user_result not in {
            "created_pending_password_setup",
            "created",
            "created_inactive",
            "updated",
            "updated_inactive",
            "unchanged",
            "linked_existing",
            "pending_activation",
        }:
            safe_warning = _record_user_issue(
                item_errors,
                values,
                user_result,
                reason_detail=user_error_detail,
            )
            if safe_warning:
                counts["warnings"].add(safe_warning)

        if user_name and user_result != "linked_existing":
            _record_mobile_conflict(values, user_name, mobile, counts)

        if user_name and not doc.user_id and values["status"] == "Inactive":
            doc.db_set("user_id", user_name, update_modified=True)
        elif user_name and not doc.user_id:
            doc.user_id = user_name
            frappe.db.savepoint("rahkaran_employee_user_link")
            try:
                _link_employee_user(doc, user_name)
                if employee_actions.get(employee_id) == "unchanged":
                    counts["employees_unchanged"] -= 1
                    counts["employees_updated"] += 1
                    employee_actions[employee_id] = "updated"
            except Exception as exc:
                frappe.db.rollback(save_point="rahkaran_employee_user_link")
                counts["records_skipped"] += 1
                counts["snapshot_safe"] = False
                _record_employee_issue(
                    item_errors,
                    values,
                    stage="User Link",
                    field="user_id",
                    reason="The Employee to User link could not be saved.",
                    reason_detail=_safe_exception_detail(exc, values),
                    severity="Error",
                    result="Partial",
                    action="Review the Employee and User records, then rerun synchronization.",
                )
                _upsert_pending_employee_user(
                    values,
                    settings,
                    False,
                    counts,
                    force_inactive=user_result in {"created", "created_pending_password_setup"},
                )
        # Employee hooks may update the linked User (for example, to assign
        # the employee role). Reassert the pending state after that linkage.
        if user_name and user_result == "pending_activation":
            user_doc = frappe.get_doc("User", user_name)
            if user_doc.enabled:
                user_doc.enabled = 0
                user_doc.set(USER_DISABLED_BY_SYNC_FIELD, 1)
                _save_user_from_sync(user_doc)

    if not dry_run:
        for employee_id, manager_id in manager_graph.items():
            if not manager_id or values_by_employee_id[employee_id]["status"] == "Inactive":
                continue
            employee_name = frappe.db.get_value(
                "Employee", {EMPLOYEE_EXTERNAL_ID: employee_id}, "name"
            )
            manager_name = frappe.db.get_value(
                "Employee", {EMPLOYEE_EXTERNAL_ID: manager_id}, "name"
            )
            if not employee_name or not manager_name:
                counts["warnings"].add(_("Mapped manager or report Employee could not be resolved"))
                _record_employee_issue(
                    item_errors,
                    values_by_employee_id.get(employee_id, {}),
                    stage="Manager Link",
                    field="reports_to",
                    reason="The mapped manager could not be resolved to an Employee.",
                    action="Review the manager employee code, then rerun synchronization.",
                )
                continue
            if employee_name == manager_name:
                counts["warnings"].add(_("Self-referencing reports_to link was rejected"))
                _record_employee_issue(
                    item_errors,
                    values_by_employee_id.get(employee_id, {}),
                    stage="Manager Link",
                    field="reports_to",
                    reason="An Employee cannot report to themself.",
                    action="Correct the source manager link, then rerun synchronization.",
                )
                continue
            frappe.db.savepoint("rahkaran_manager_link")
            try:
                doc = frappe.get_doc("Employee", employee_name)
                if doc.reports_to != manager_name:
                    doc.db_set("reports_to", manager_name, update_modified=True)
                    doc.reports_to = manager_name
                    doc.update_nsm_model()
                    if employee_actions.get(employee_id) == "unchanged":
                        counts["employees_unchanged"] -= 1
                        counts["employees_updated"] += 1
                        employee_actions[employee_id] = "updated"
            except Exception as exc:
                frappe.db.rollback(save_point="rahkaran_manager_link")
                counts["records_skipped"] += 1
                counts["snapshot_safe"] = False
                counts["warnings"].add(_safe_error(exc))
                _record_employee_issue(
                    item_errors,
                    values_by_employee_id.get(employee_id, {}),
                    stage="Manager Link",
                    field="reports_to",
                    reason="ERPNext rejected the manager relationship update.",
                    reason_detail=_safe_exception_detail(
                        exc, values_by_employee_id.get(employee_id, {})
                    ),
                    action="Review the manager hierarchy, then rerun synchronization.",
                )

    return counts, len(rows), snapshot_ids


def _deactivate_missing(settings, records_read, snapshot_ids, counts, dry_run):
    if dry_run:
        return 0
    try:
        approved = int(_setting(settings, "approved_snapshot_row_count"))
    except (TypeError, ValueError):
        approved = -1
    if (
        not _setting(settings, "full_snapshot_verified")
        or approved != records_read
        or not counts["snapshot_safe"]
        or counts["records_skipped"]
    ):
        counts["warnings"].add(
            _(
                "Bulk deactivation skipped: full Snapshot, valid rows "
                "and exact count were not approved"
            )
        )
        return 0
    maximum = int(_setting(settings, "max_rows", 20000) or 20000)
    if records_read >= maximum:
        counts["warnings"].add(_("Bulk deactivation skipped: report may be truncated"))
        return 0

    deactivated = 0
    records = frappe.get_all(
        "Employee",
        filters={EMPLOYEE_EXTERNAL_ID: ["is", "set"], "status": "Active"},
        fields=["name", EMPLOYEE_EXTERNAL_ID, "user_id"],
    )
    for record in records:
        if record.get(EMPLOYEE_EXTERNAL_ID) in snapshot_ids:
            continue
        employee = frappe.get_doc("Employee", record.name)
        _save_employee_from_sync(employee, {"status": "Inactive"})
        if record.user_id and _managed_user(record.user_id):
            user = frappe.get_doc("User", record.user_id)
            if user.enabled:
                user.enabled = 0
                user.set(USER_DISABLED_BY_SYNC_FIELD, 1)
                _save_user_from_sync(user)
        deactivated += 1
    return deactivated


def _safe_error(exc):
    """Persist only the exception class, never untrusted error text or report values."""
    error_type = type(exc).__name__
    if not error_type.isidentifier():
        error_type = "Error"
    return _("Synchronization failed ({0}).").format(error_type[:80])


def _save_log(log, **values):
    for fieldname, value in values.items():
        if log.meta.has_field(fieldname):
            log.set(fieldname, value)
    log.save(ignore_permissions=True)


def _update_settings(settings, status, message="", error="", sync_at=None, snapshot_count=None):
    values = {"last_sync_status": status, "last_sync_error": error[:1000] if error else ""}
    if message:
        values["last_sync_message"] = message[:1000]
    if sync_at:
        values["last_sync_at"] = sync_at
    if snapshot_count is not None:
        values["last_employee_snapshot_count"] = snapshot_count
    for fieldname, value in values.items():
        if settings.meta.has_field(fieldname):
            settings.db_set(fieldname, value, update_modified=False)


def _sync_outcome_status(dry_run, records_read, employee_counts, organization, warnings):
    employees_processed = sum(
        employee_counts.get(fieldname, 0)
        for fieldname in ("employees_created", "employees_updated", "employees_unchanged")
    )
    if records_read and employees_processed * 2 < records_read:
        return "Failed"

    non_blocking_snapshot_warnings = {
        _("Bulk deactivation skipped: full Snapshot, valid rows and exact count were not approved"),
        _("Bulk deactivation skipped: report may be truncated"),
    }
    actionable_warnings = set(warnings) - non_blocking_snapshot_warnings
    has_issues = bool(
        employee_counts.get("records_skipped")
        or employee_counts.get("item_errors")
        or organization.get("organization_skipped")
        or actionable_warnings
        or employee_counts.get("users_pending_activation")
        or employee_counts.get("users_pending_employee")
    )
    if has_issues:
        return "Partial Success"

    changes = sum(
        employee_counts.get(fieldname, 0)
        for fieldname in (
            "employees_created",
            "employees_updated",
            "users_created",
            "users_updated",
        )
    ) + sum(
        organization.get(fieldname, 0)
        for fieldname in (
            "departments_created",
            "departments_updated",
            "designations_created",
            "designations_updated",
            "employee_groups_created",
            "employee_groups_updated",
            "employee_group_members_added",
            "employee_group_members_removed",
            "employee_grades_created",
            "employee_grades_updated",
            "branches_created",
            "employee_grade_links_updated",
            "branch_links_updated",
            "cost_centers_created",
            "cost_centers_updated",
            "employee_cost_center_links_updated",
            "department_cost_center_links_updated",
            "employee_approvers_updated",
            "department_approvers_updated",
            "approver_roles_added",
            "approver_roles_removed",
            "organization_nodes_created",
            "organization_nodes_updated",
            "department_links_updated",
            "designation_links_updated",
            "reports_to_updated",
        )
    )
    link_changes = organization.get("employee_links", {})
    changes += sum(
        link_changes.get(fieldname, 0) for fieldname in ("linked", "cleared", "stale_cleared")
    )
    if not changes:
        return "No Changes"
    return "Dry Run" if dry_run else "Success"


def _sync_organization(settings, dry_run):
    if not _setting(settings, "organization_report_path") or not _setting(
        settings, "organization_report_title"
    ):
        return {
            "departments_created": 0,
            "departments_updated": 0,
            "designations_created": 0,
            "designations_updated": 0,
            "employee_groups_created": 0,
            "employee_groups_updated": 0,
            "employee_grades_created": 0,
            "employee_grades_updated": 0,
            "branches_created": 0,
            "branches_unchanged": 0,
            "cost_centers_created": 0,
            "cost_centers_updated": 0,
            "organization_skipped": 0,
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
            "standard_department_map": {},
            "standard_designation_map": {},
            "standard_employee_grade_map": {},
            "standard_employee_group_map": {},
            "standard_branch_map": {},
            "standard_cost_center_map": {},
            "designation_employee_codes": set(),
            "employee_designations_by_code": {},
            "employee_designation_issues_by_code": {},
            "item_errors": [],
            "organization_conflicts": 0,
            "organization_snapshot_complete": False,
            "warnings": [_("Organization report path or section title is not configured")],
        }
    section = _read_section(settings, "organization")
    rows = section["rows"]
    maximum = int(_setting(settings, "max_rows", 20000) or 20000)
    if not rows:
        frappe.throw(_("The organization report contains no rows."))
    if len(rows) >= maximum:
        frappe.throw(_("The organization report reached its row limit and may be truncated."))
    organization_mapping = _mapping(
        settings,
        "organization",
        ORGANIZATION_FIELDS,
        section["columns"],
        required=(
            "node_key",
            "parent_key",
            "node_type",
            "department_code",
            "department_name",
            "post_code",
            "post_title",
            "employee_number",
            "designation_name",
            "employee_grade_code",
            "employee_grade_title",
            "employee_group",
            "cost_center",
        ),
    )
    # This is the only verified cross-report identity pair. Never let a UI
    # mapping silently change the join to a name, mobile, or similarly named ID.
    if organization_mapping.get("employee_number") != "EmployeeCode":
        frappe.throw(_("Organization employee_number must map to the EmployeeCode source column."))
    normalized_rows = _normalize_organization_rows(rows, organization_mapping)
    section_for_graph = {**section, "rows": normalized_rows}
    graph = build_organization_graph(normalized_rows)
    snapshot_complete = _organization_snapshot_is_complete(settings, section_for_graph, graph)
    persistence = persist_organization_graph(
        graph, dry_run=dry_run, complete_snapshot=snapshot_complete
    )
    standard = sync_standard_departments_and_designations(
        graph,
        _setting(settings, "default_company"),
        dry_run=dry_run,
        branch_cost_center_mapping=_json_object(
            _setting(settings, "branch_cost_center_mapping")
            or json.dumps(BRANCH_COST_CENTER_MAPPING_DEFAULTS, ensure_ascii=False),
            _("Branch Cost Center Mapping"),
        ),
        cost_center_code_pattern=_setting(settings, "cost_center_code_pattern"),
    )
    designation_titles_by_code = {}
    designation_codes_without_unique_title = set()
    for node in graph["nodes"].values():
        if node.get("NodeType") != "متصدی":
            continue
        employee_code = node.get("EmployeeCode")
        if not isinstance(employee_code, str) or not employee_code.strip():
            continue
        employee_code = employee_code.strip()
        title = node.get("JobTitle")
        title = title.strip() if isinstance(title, str) else ""
        if not title:
            designation_codes_without_unique_title.add(employee_code)
            continue
        designation_titles_by_code.setdefault(employee_code, set()).add(title)
    employee_designations_by_code = {}
    employee_designation_issues_by_code = {}
    designation_employee_codes = (
        set(designation_titles_by_code) | designation_codes_without_unique_title
    )
    for employee_code in designation_employee_codes:
        titles = designation_titles_by_code.get(employee_code, set())
        if len(titles) > 1 or (
            titles and employee_code in designation_codes_without_unique_title
        ):
            employee_designation_issues_by_code[employee_code] = {
                "reason": (
                    "OrganizationalPostJobs has ambiguous JobTitle values for this EmployeeCode; "
                    "Designation was left unchanged."
                ),
                "source_value": ", ".join(sorted(titles)),
            }
        elif not titles:
            employee_designation_issues_by_code[employee_code] = {
                "reason": (
                    "OrganizationalPostJobs has no JobTitle for this EmployeeCode; "
                    "Designation was left unchanged."
                ),
                "source_value": None,
            }
        else:
            title = next(iter(titles))
            designation = standard["designation_map"].get(title)
            if designation:
                employee_designations_by_code[employee_code] = designation
            else:
                employee_designation_issues_by_code[employee_code] = {
                    "reason": (
                        "OrganizationalPostJobs JobTitle does not resolve to one synchronized "
                        "Designation; Designation was left unchanged."
                    ),
                    "source_value": title,
                }
    item_errors = []
    for parent_key in graph["missing_parents"]:
        _record_employee_issue(
            item_errors,
            {},
            source="Organization Report",
            stage="Hierarchy Validation",
            field="ParentKey",
            source_value=parent_key,
            reason="Organization node refers to a parent that is not in the report.",
            action="Review the organization hierarchy and rerun synchronization.",
        )
    item_errors.extend(_organization_issue_details(standard["issues"]))

    # The hire-date source is selected by the configured mapping. The identity
    # join remains fixed to employeeCode ↔ EmployeeCode regardless of mapping.
    facts, ambiguous = {}, set()
    for row in normalized_rows:
        values = _mapped(row, organization_mapping)
        code = values.get("employee_number")
        if not isinstance(code, str) or not code.strip():
            continue
        code = code.strip()
        fact = {}
        value = values.get("date_of_joining")
        if value not in (None, ""):
            fact["date_of_joining"] = value.strip() if isinstance(value, str) else value
        if code not in facts:
            facts[code] = fact
            continue
        for target, value in fact.items():
            if facts[code].get(target) not in (None, "", value):
                ambiguous.add(code)
            else:
                facts[code][target] = value

    return {
        "departments_created": standard["departments_created"],
        "departments_updated": standard["departments_updated"],
        "departments_unchanged": standard["departments_unchanged"],
        "designations_created": standard["designations_created"],
        "designations_updated": standard["designations_updated"],
        "designations_unchanged": standard["designations_unchanged"],
        "employee_groups_created": standard["employee_groups_created"],
        "employee_groups_updated": standard["employee_groups_updated"],
        "employee_grades_created": standard["employee_grades_created"],
        "employee_grades_updated": standard["employee_grades_updated"],
        "branches_created": standard["branches_created"],
        "branches_unchanged": standard["branches_unchanged"],
        "cost_centers_created": standard["cost_centers_created"],
        "cost_centers_updated": standard["cost_centers_updated"],
        "department_links_updated": 0,
        "designation_links_updated": 0,
        "employee_grade_links_updated": 0,
        "employee_group_members_added": 0,
        "employee_group_members_removed": 0,
        "employee_group_members_unchanged": 0,
        "branch_links_updated": 0,
        "reports_to_updated": 0,
        "employees_organization_unchanged": 0,
        "organization_skipped": len(standard["issues"]),
        "employee_facts": facts,
        "ambiguous_employee_facts": ambiguous,
        "department_ids": set(),
        "designation_ids": set(standard["designation_map"].values()),
        "standard_department_map": standard["department_map"],
        "standard_designation_map": standard["designation_map"],
        "standard_employee_grade_map": standard["employee_grade_map"],
        "standard_employee_group_map": standard["employee_group_map"],
        "standard_branch_map": standard["branch_map"],
        "standard_cost_center_map": standard["cost_center_map"],
        "designation_employee_codes": designation_employee_codes,
        "employee_designations_by_code": employee_designations_by_code,
        "employee_designation_issues_by_code": employee_designation_issues_by_code,
        "item_errors": item_errors,
        "organization_conflicts": len(ambiguous),
        "organization_snapshot_complete": snapshot_complete,
        "organization_graph": graph,
        "organization_nodes_read": graph["node_count"],
        "organization_nodes_created": persistence["created"],
        "organization_nodes_updated": persistence["updated"],
        "organization_nodes_unchanged": persistence["unchanged"],
        "organization_nodes_missing_parent": persistence["missing_parent_nodes"],
        "organization_employee_stale_links_cleared": persistence["stale_employee_links_cleared"],
        "organization_nodes_deactivated": persistence["source_nodes_deactivated"],
        "warnings": [
            _("Organization node has a missing parent link.")
            for _parent in graph["missing_parents"]
        ],
    }


def _organization_snapshot_is_complete(settings, section, graph):
    """Require explicit attestation and a structurally complete, below-cap snapshot."""
    rows = section.get("rows") if isinstance(section, dict) else None
    maximum = int(_setting(settings, "max_rows", 20000) or 20000)
    total_rows = section.get("total_rows") if isinstance(section, dict) else None
    if total_rows is not None and total_rows != len(rows or []):
        return False
    if isinstance(section, dict) and any(
        section.get(key) is True for key in ("truncated", "is_truncated")
    ):
        return False
    return bool(
        _setting(settings, "organization_full_snapshot_verified") in (1, "1", True)
        and _setting(settings, "organization_report_status") == "Verified"
        and isinstance(rows, list)
        and 0 < len(rows) < maximum
        and graph.get("node_count", 0) > 0
        and not graph.get("missing_parents")
    )


def run_sync(dry_run=False, retry_of=None, lock_token=None):
    """Run one manual or scheduled sync while preventing parallel executions."""
    started_clock = time.monotonic()
    settings = frappe.get_single("Rahkaran Settings")
    lock = frappe.cache().lock(SYNC_LOCK_KEY, timeout=3600, blocking_timeout=0)
    if not lock.acquire(blocking=False, token=lock_token):
        frappe.throw(_("A Rahkaran synchronization is already running."))

    log = None
    try:
        log = frappe.get_doc(
            {
                "doctype": "Rahkaran Sync Log",
                "status": "Running",
                "dry_run": int(bool(dry_run)),
                "retry_of": retry_of,
                "started_at": now_datetime(),
            }
        ).insert(ignore_permissions=True)

        reports_verified = all(
            getattr(settings, fieldname, None) == "Verified"
            for fieldname in ("employee_report_status", "organization_report_status")
        )
        schema_warnings = []
        if not reports_verified:
            message = _("Both report schemas must be verified before a real synchronization.")
            if not dry_run:
                _save_log(
                    log,
                    status="Failed",
                    ended_at=now_datetime(),
                    duration_ms=int((time.monotonic() - started_clock) * 1000),
                    error_message=message,
                )
                _update_settings(settings, "Failed", error=message)
                return {
                    "ok": False,
                    "status": "Failed",
                    "dry_run": False,
                    "log": log.name,
                    "error": message,
                }
            schema_warnings.append(
                _(
                    "Report schemas are not verified; this Dry Run cannot "
                    "approve live synchronization."
                )
            )

        try:
            organization = _sync_organization(settings, bool(dry_run))
        except Exception as exc:
            # Keep employee and User synchronization available when the optional
            # organization report is unavailable or has not been mapped.
            organization = {
                "departments_created": 0,
                "departments_updated": 0,
                "designations_created": 0,
                "designations_updated": 0,
                "employee_groups_created": 0,
                "employee_groups_updated": 0,
                "employee_grades_created": 0,
                "employee_grades_updated": 0,
                "branches_created": 0,
                "branches_unchanged": 0,
                "cost_centers_created": 0,
                "cost_centers_updated": 0,
                "organization_skipped": 0,
                "employee_facts": {},
                "ambiguous_employee_facts": set(),
                "department_ids": set(),
                "designation_ids": set(),
                "item_errors": [
                    {
                        "source": _("Organization Report"),
                        "stage": _("Report Validation"),
                        "field": "report",
                        "source_value": "",
                        "employee_code": "",
                        "employee_name": "",
                        "safe_reason": _("Organization report failed structural validation."),
                        "severity": "Error",
                        "result": "Skipped",
                        "action": _("Review the report structure, then rerun synchronization."),
                    }
                ],
                "organization_conflicts": 1,
                "organization_snapshot_complete": False,
                "standard_department_map": {},
                "standard_designation_map": {},
                "standard_employee_grade_map": {},
                "standard_employee_group_map": {},
                "standard_branch_map": {},
                "standard_cost_center_map": {},
                "warnings": [_("Organization report unavailable: {0}").format(_safe_error(exc))],
            }
        try:
            employee_section = _read_section(settings, "employee")
            employee_counts, records_read, snapshot_ids = _sync_employees(
                settings, employee_section, organization, bool(dry_run)
            )
            employee_counts["organization_conflicts"] = int(
                organization.get("organization_conflicts", 0)
            )
            if organization.get("organization_graph"):
                organization["employee_links"] = link_organization_employees(
                    organization["organization_graph"],
                    dry_run=bool(dry_run),
                )
                employee_organization = sync_employee_organization(
                    organization["organization_graph"],
                    _setting(settings, "default_company"),
                    organization.get("standard_department_map", {}),
                    organization.get("standard_designation_map", {}),
                    dry_run=bool(dry_run),
                    employee_grade_map=organization.get("standard_employee_grade_map", {}),
                    employee_group_map=organization.get("standard_employee_group_map", {}),
                    branch_map=organization.get("standard_branch_map", {}),
                    cost_center_map=organization.get("standard_cost_center_map", {}),
                    complete_snapshot=organization.get("organization_snapshot_complete", False),
                )
                for fieldname in (
                    "department_links_updated",
                    "designation_links_updated",
                    "branch_links_updated",
                    "employee_grade_links_updated",
                    "employee_group_members_added",
                    "employee_group_members_removed",
                    "employee_group_members_unchanged",
                    "employee_cost_center_links_updated",
                    "department_cost_center_links_updated",
                    "employee_approvers_updated",
                    "department_approvers_updated",
                    "approver_roles_added",
                    "approver_roles_removed",
                    "reports_to_updated",
                    "employees_organization_unchanged",
                    "employees_organization_skipped",
                ):
                    organization[fieldname] = employee_organization[fieldname]
                employee_org_errors = _organization_issue_details(employee_organization["issues"])
                organization.setdefault("item_errors", []).extend(employee_org_errors)
                organization["organization_skipped"] = organization.get(
                    "organization_skipped", 0
                ) + len(employee_org_errors)
        except Exception as exc:
            # Employee data is the required source; organization sync remains optional.
            raise exc

        employee_counts["employees_deactivated"] = _deactivate_missing(
            settings, records_read, snapshot_ids, employee_counts, bool(dry_run)
        )
        exit_history_json = None
        if not dry_run:
            try:
                history_mapping = _mapping(
                    settings, "employee", EMPLOYEE_FIELDS, employee_section["columns"],
                    required=("employee_id", "employee_status"),
                )
                if history_mapping.get("inactive_date") in {
                    column.get("name") for column in employee_section["columns"]
                    if isinstance(column, dict)
                }:
                    history = collect_exit_history(
                        settings, employee_section, history_mapping,
                        _json_values(
                            _setting(settings, "inactive_status_values"),
                            _("Inactive Status Values"),
                        ),
                    )
                    exit_history_json = serialize_exit_history(history)
                    if history["invalid_dates"]:
                        schema_warnings.append(
                            _(
                                "Some inactive records have no valid exit date "
                                "and are excluded from exit history."
                            )
                        )
                    if history["date_mismatches"]:
                        schema_warnings.append(
                            _("Some recorded Employee exit dates differ from Rahkaran.")
                        )
            except (TypeError, ValueError):
                schema_warnings.append(
                    _("Exit history could not be refreshed because the source snapshot is invalid.")
                )
        ended = now_datetime()
        warnings = sorted(
            set(employee_counts["warnings"])
            | set(organization.get("warnings", []))
            | set(schema_warnings)
        )
        created = (
            employee_counts["employees_created"]
            + employee_counts["users_created"]
            + employee_counts.get("employment_types_created", 0)
            + organization.get("departments_created", 0)
            + organization.get("designations_created", 0)
            + organization.get("employee_groups_created", 0)
            + organization.get("employee_grades_created", 0)
            + organization.get("employee_grades_updated", 0)
            + organization.get("branches_created", 0)
            + organization.get("cost_centers_created", 0)
        )
        updated = (
            employee_counts["employees_updated"]
            + employee_counts["users_updated"]
            + employee_counts.get("employment_types_updated", 0)
            + organization.get("departments_updated", 0)
            + organization.get("designations_updated", 0)
            + organization.get("employee_groups_updated", 0)
            + organization.get("employee_group_members_added", 0)
            + organization.get("employee_group_members_removed", 0)
            + organization.get("employee_grade_links_updated", 0)
            + organization.get("branch_links_updated", 0)
            + organization.get("department_links_updated", 0)
            + organization.get("designation_links_updated", 0)
            + organization.get("reports_to_updated", 0)
            + organization.get("cost_centers_updated", 0)
            + organization.get("employee_cost_center_links_updated", 0)
            + organization.get("department_cost_center_links_updated", 0)
            + organization.get("employee_approvers_updated", 0)
            + organization.get("department_approvers_updated", 0)
            + organization.get("approver_roles_added", 0)
            + organization.get("approver_roles_removed", 0)
        )
        organization_links = organization.get("employee_links", {})
        organization_details = organization.get("item_errors", [])
        all_item_errors = employee_counts.get("item_errors", []) + organization_details
        duration_ms = int((time.monotonic() - started_clock) * 1000)
        run_status = _sync_outcome_status(
            bool(dry_run), records_read, employee_counts, organization, warnings
        )
        message = _(
            "Read {0}; Employees created {1}, updated {2}; Users created {3}, updated {4}, "
            "failed {5}."
        ).format(
            records_read,
            employee_counts["employees_created"],
            employee_counts["employees_updated"],
            employee_counts["users_created"],
            employee_counts["users_updated"],
            employee_counts.get("users_failed", 0),
        )
        _save_log(
            log,
            exit_history_json=exit_history_json,
            status=run_status,
            ended_at=ended,
            duration_ms=duration_ms,
            records_read=records_read,
            records_created=created,
            records_updated=updated,
            employees_created=employee_counts["employees_created"],
            employees_updated=employee_counts["employees_updated"],
            users_created=employee_counts["users_created"],
            users_updated=employee_counts["users_updated"],
            users_failed=employee_counts.get("users_failed", 0),
            users_unchanged=employee_counts.get("users_unchanged", 0),
            users_linked_existing=employee_counts.get("users_linked_existing", 0),
            users_pending_activation=employee_counts.get("users_pending_activation", 0),
            users_inactive=employee_counts.get("users_inactive", 0),
            users_pending_employee=employee_counts.get("users_pending_employee", 0),
            users_mobile_conflicts=employee_counts.get("users_mobile_conflicts", 0),
            employees_deactivated=employee_counts["employees_deactivated"],
            employees_missing_mobile=employee_counts.get("employees_missing_mobile", 0),
            employees_missing_national_id=employee_counts.get("employees_missing_national_id", 0),
            employees_missing_hire_date=employee_counts.get("employees_missing_hire_date", 0),
            departments_created=organization.get("departments_created", 0),
            departments_updated=organization.get("departments_updated", 0),
            designations_created=organization.get("designations_created", 0),
            designations_updated=organization.get("designations_updated", 0),
            employee_groups_created=organization.get("employee_groups_created", 0),
            employee_groups_updated=organization.get("employee_groups_updated", 0),
            employee_group_members_added=organization.get("employee_group_members_added", 0),
            employee_group_members_removed=organization.get("employee_group_members_removed", 0),
            employee_grades_created=organization.get("employee_grades_created", 0),
            employee_grades_updated=organization.get("employee_grades_updated", 0),
            employee_grade_links_updated=organization.get("employee_grade_links_updated", 0),
            employee_branch_links_updated=organization.get("branch_links_updated", 0),
            branches_created=organization.get("branches_created", 0),
            cost_centers_created=organization.get("cost_centers_created", 0),
            cost_centers_updated=organization.get("cost_centers_updated", 0),
            employee_cost_center_links_updated=organization.get(
                "employee_cost_center_links_updated", 0
            ),
            department_cost_center_links_updated=organization.get(
                "department_cost_center_links_updated", 0
            ),
            employee_approvers_updated=organization.get("employee_approvers_updated", 0),
            department_approvers_updated=organization.get("department_approvers_updated", 0),
            approver_roles_added=organization.get("approver_roles_added", 0),
            approver_roles_removed=organization.get("approver_roles_removed", 0),
            employment_types_created=employee_counts.get("employment_types_created", 0),
            employment_types_updated=employee_counts.get("employment_types_updated", 0),
            employee_departments_updated=organization.get("department_links_updated", 0),
            employee_designations_updated=organization.get("designation_links_updated", 0),
            employees_reports_to_updated=organization.get("reports_to_updated", 0),
            organization_conflicts=employee_counts.get("organization_conflicts", 0),
            organization_nodes_read=organization.get("organization_nodes_read", 0),
            organization_nodes_created=organization.get("organization_nodes_created", 0),
            organization_nodes_updated=organization.get("organization_nodes_updated", 0),
            organization_nodes_unchanged=organization.get("organization_nodes_unchanged", 0),
            organization_nodes_missing_parent=organization.get(
                "organization_nodes_missing_parent", 0
            ),
            organization_employee_links=organization_links.get("linked", 0),
            organization_employee_unmatched=organization_links.get("unmatched", 0),
            organization_employee_ambiguous=organization_links.get("ambiguous", 0),
            organization_employee_stale_links_cleared=organization.get(
                "organization_employee_stale_links_cleared", 0
            ),
            records_skipped=employee_counts["records_skipped"]
            + organization["organization_skipped"],
            warning_message="\n".join(warnings),
            item_errors=all_item_errors,
        )
        _update_settings(
            settings,
            run_status,
            message,
            "\n".join(warnings),
            sync_at=None if dry_run else ended,
            snapshot_count=records_read if employee_counts["snapshot_safe"] else None,
        )
        success = run_status in {"Success", "No Changes", "Partial Success", "Dry Run"}
        return {
            "ok": success,
            "status": run_status,
            "dry_run": bool(dry_run),
            "log": log.name,
            "records_read": records_read,
            **{
                key: value
                for key, value in employee_counts.items()
                if key not in {"warnings", "snapshot_safe", "item_errors"}
            },
            **{
                key: value
                for key, value in organization.items()
                if key
                not in {
                    "warnings",
                    "employee_facts",
                    "ambiguous_employee_facts",
                    "department_ids",
                    "designation_ids",
                    "organization_graph",
                    "item_errors",
                    "employee_links",
                    "standard_department_map",
                    "standard_designation_map",
                    "standard_employee_grade_map",
                    "standard_employee_group_map",
                    "employment_type_names",
                }
            },
            "warnings": warnings,
            **(
                {}
                if success
                else {
                    "error": _(
                        "Synchronization completed with failures or partial results. "
                        "Review Sync Log details."
                    )
                }
            ),
        }
    except Exception as exc:
        message = _safe_error(exc)
        if log:
            _save_log(log, status="Failed", ended_at=now_datetime(), error_message=message)
        _update_settings(settings, "Failed", error=message)
        return {
            "ok": False,
            "dry_run": bool(dry_run),
            "log": log.name if log else None,
            "error": message,
        }
    finally:
        try:
            lock.release()
        except Exception:
            frappe.logger("frappe_rahkaran").warning(
                "Could not release the expired Rahkaran sync lock"
            )


def run_scheduled_sync():
    """Dynamic Scheduled Job Type entrypoint; manual runs do not depend on these flags."""
    settings = frappe.get_single("Rahkaran Settings")
    if not _setting(settings, "enabled") or not _setting(settings, "sync_enabled"):
        return {"ok": True, "skipped": True, "reason": "scheduled synchronization disabled"}
    return run_sync(dry_run=False)
