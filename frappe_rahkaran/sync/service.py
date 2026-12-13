"""Configurable, idempotent synchronization from verified Rahkaran report sections."""

import json
import re

import frappe
from frappe import _
from frappe.utils import getdate, now_datetime

from frappe_rahkaran.reporting.report_client import read_report

EMPLOYEE_FIELDS = {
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
    "department_id",
    "department_name",
    "designation_id",
    "designation_name",
    "manager_id",
}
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
}
ORG_EMPLOYEE_FACTS = EMPLOYEE_FIELDS - {"employee_id"}
NATIONAL_ID_PATTERN = re.compile(r"^[0-9]{10}$")
EMAIL_DOMAIN_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$", re.I)
EMPLOYEE_EXTERNAL_ID = "custom_rahkaran_employee_id"
DEPARTMENT_EXTERNAL_ID = "custom_rahkaran_department_id"
DESIGNATION_EXTERNAL_ID = "custom_rahkaran_designation_id"
USER_MANAGED_FIELD = "custom_rahkaran_managed"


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


def _read_section(settings, report_type):
    path = (_setting(settings, f"{report_type}_report_path") or "").strip()
    title = (_setting(settings, f"{report_type}_report_title") or "").strip()
    if not path or not title:
        frappe.throw(
            _("Configure the {0} report path and exact section title first.").format(report_type)
        )
    sections = read_report(path)
    if not isinstance(sections, list):
        frappe.throw(_("The {0} report response is invalid.").format(report_type))
    matched = [section for section in sections if section.get("title") == title]
    if len(matched) != 1:
        frappe.throw(_("The configured {0} section was not found uniquely.").format(report_type))
    section = matched[0]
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
    for target, source in mapping.items():
        if not isinstance(source, str) or source not in available:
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
                    result["warnings"].append("Unresolved Department parent; child skipped")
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
                result["warnings"].append("A Department failed ERPNext validation")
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
            result["warnings"].append("A Designation failed ERPNext validation")

    result["employee_facts"] = facts
    result["ambiguous_employee_facts"] = ambiguous
    result["department_ids"] = set(departments)
    result["designation_ids"] = set(designation_names)
    return result


def _merge_org_facts(values, facts, ambiguous):
    external_id = values["employee_id"]
    if external_id in ambiguous:
        return False
    for fieldname, value in facts.get(external_id, {}).items():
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


def _employee_values(values, settings, status, dry_run=False, organization=None):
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
    if values.get("mobile_no"):
        data["cell_number"] = str(values["mobile_no"]).strip()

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
                value = getdate(value)
            except (TypeError, ValueError):
                frappe.throw(_("Mapped {0} is not a valid Frappe date.").format(fieldname))
        data[fieldname] = value

    for fieldname, doctype, id_field, title_field in (
        ("department", "Department", DEPARTMENT_EXTERNAL_ID, "department_name"),
        ("designation", "Designation", DESIGNATION_EXTERNAL_ID, "designation_name"),
    ):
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
            if not linked_name:
                frappe.throw(_("Mapped {0} identifier has not been synchronized.").format(doctype))
            data[fieldname] = linked_name
        elif title:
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
                frappe.throw(_("Mapped {0} name is missing or ambiguous.").format(doctype))
            data[fieldname] = names[0]

    employment_type = values.get("employment_type")
    if employment_type and not frappe.db.exists("Employment Type", employment_type):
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
            return user_name, "updated" if _managed_user(user_name) else "linked_existing"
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
        doc.first_name = full_name or doc.first_name
        doc.username = username
        if mobile:
            doc.mobile_no = mobile
        if not active:
            doc.enabled = 0
            doc.save(ignore_permissions=True)
            return doc.name, "updated_inactive"
        # Do not silently reactivate a previously disabled account.
        if not doc.enabled:
            return doc.name, "pending_activation"
        doc.save(ignore_permissions=True)
        return doc.name, "updated"

    if not full_name:
        return None, "user_name_missing"
    doc = frappe.get_doc(
        {
            "doctype": "User",
            "email": email,
            "username": username,
            "first_name": full_name,
            "mobile_no": mobile or None,
            "user_type": "System User",
            "enabled": int(can_send_welcome),
            USER_MANAGED_FIELD: 1,
            "send_welcome_email": int(can_send_welcome),
        }
    )
    doc.insert(ignore_permissions=True, ignore_mandatory=True)
    if not active:
        return doc.name, "created_inactive"
    if not can_send_welcome:
        # Frappe's User defaults can re-enable a newly inserted record; keep
        # accounts pending password setup explicitly disabled.
        doc.enabled = 0
        doc.save(ignore_permissions=True)
        return doc.name, "pending_activation"
    return doc.name, "created_pending_password_setup"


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

    canonical, warnings = [], set()
    snapshot_safe, seen = True, set()
    for row in rows:
        values = _mapped(row, mapping)
        employee_id = _identifier(values.get("employee_id"))
        if not employee_id or employee_id in seen:
            snapshot_safe = False
            warnings.add("Missing or duplicate Rahkaran Employee ID")
            continue
        seen.add(employee_id)
        values["employee_id"] = employee_id
        if not _merge_org_facts(
            values, organization["employee_facts"], organization["ambiguous_employee_facts"]
        ):
            snapshot_safe = False
            warnings.add("Organization report has conflicting Employee facts")
            continue
        state = _status(values.get("employee_status"), active, inactive)
        if state is None:
            snapshot_safe = False
            warnings.add("Unknown or missing Employee status")
            continue
        values["status"] = state
        canonical.append(values)

    manager_graph = _validate_manager_graph(canonical)
    counts = {
        "employees_created": 0,
        "employees_updated": 0,
        "users_created": 0,
        "users_updated": 0,
        "users_linked_existing": 0,
        "users_pending_activation": 0,
        "users_inactive": 0,
        "records_skipped": len(rows) - len(canonical),
        "employees_deactivated": 0,
        "warnings": warnings,
        "snapshot_safe": snapshot_safe,
    }
    snapshot_ids = {row["employee_id"] for row in canonical}

    for values in canonical:
        employee_id = values["employee_id"]
        try:
            data = _employee_values(
                values, settings, values["status"], dry_run=dry_run, organization=organization
            )
        except Exception as exc:
            counts["records_skipped"] += 1
            counts["snapshot_safe"] = False
            counts["warnings"].add(_safe_error(exc))
            continue
        existing_name = _find_one("Employee", {EMPLOYEE_EXTERNAL_ID: employee_id}, "Employee")
        if not existing_name and not data.get("date_of_joining"):
            counts["records_skipped"] += 1
            counts["snapshot_safe"] = False
            counts["warnings"].add("New Employee has no explicitly mapped verified date_of_joining")
            continue

        national_id = values.get("national_id")
        mobile = values.get("mobile_no")
        full_name = values.get("full_name") or " ".join(
            part for part in (values.get("first_name"), values.get("last_name")) if part
        )
        if dry_run:
            if national_id not in (None, ""):
                user_result = _upsert_user(
                    national_id, str(full_name), mobile, values["status"], settings, True
                )[1]
                if user_result in ("created", "created_inactive"):
                    counts["users_created"] += 1
                elif user_result == "updated":
                    counts["users_updated"] += 1
                elif user_result == "linked_existing":
                    counts["users_linked_existing"] += 1
                elif user_result == "pending_activation":
                    counts["users_pending_activation"] += 1
                elif user_result not in ("no_national_id",):
                    counts["warnings"].add(user_result)
            else:
                counts["warnings"].add("Employee has no national ID; User was not created")
            counts["employees_updated" if existing_name else "employees_created"] += 1
            continue

        if existing_name:
            doc = frappe.get_doc("Employee", existing_name)
        else:
            if not _setting(settings, "default_company"):
                counts["records_skipped"] += 1
                counts["snapshot_safe"] = False
                counts["warnings"].add("Company is not configured")
                continue
            doc = frappe.get_doc({"doctype": "Employee", **data, EMPLOYEE_EXTERNAL_ID: employee_id})

        for fieldname, value in data.items():
            if value not in (None, ""):
                setattr(doc, fieldname, value)
        setattr(doc, EMPLOYEE_EXTERNAL_ID, employee_id)

        frappe.db.savepoint("rahkaran_employee_row")
        try:
            if existing_name:
                doc.save(ignore_permissions=True)
                counts["employees_updated"] += 1
            else:
                # Do not invent Gender or Date of Birth for mandatory HRMS fields.
                doc.insert(ignore_permissions=True, ignore_mandatory=True)
                counts["employees_created"] += 1
        except Exception as exc:
            frappe.db.rollback(save_point="rahkaran_employee_row")
            counts["records_skipped"] += 1
            counts["snapshot_safe"] = False
            counts["warnings"].add(_safe_error(exc))
            continue

        # Create/update a User only after Employee persistence succeeds. This
        # avoids sending a welcome message for a rejected Employee row.
        user_name, user_result = None, "no_national_id"
        if national_id not in (None, ""):
            try:
                user_name, user_result = _upsert_user(
                    national_id, str(full_name), mobile, values["status"], settings, False
                )
            except Exception as exc:
                counts["warnings"].add(_safe_error(exc))
                user_result = "user_sync_failed"
        else:
            counts["warnings"].add("Employee has no national ID; User was not created")

        if user_result in ("created_pending_password_setup", "created"):
            counts["users_created"] += 1
            counts["users_pending_activation"] += 1
        elif user_result == "created_inactive":
            counts["users_created"] += 1
            counts["users_inactive"] += 1
        elif user_result == "updated":
            counts["users_updated"] += 1
        elif user_result == "updated_inactive":
            counts["users_updated"] += 1
            counts["users_inactive"] += 1
        elif user_result == "linked_existing":
            counts["users_linked_existing"] += 1
        elif user_result == "pending_activation":
            counts["users_pending_activation"] += 1
        elif user_result not in ("no_national_id", "user_sync_failed"):
            counts["records_skipped"] += 1
            counts["warnings"].add(user_result)

        if user_name and not doc.user_id:
            doc.user_id = user_name
            doc.save(ignore_permissions=True)
        # Employee hooks may update the linked User (for example, to assign
        # the employee role). Reassert the pending state after that linkage.
        if user_name and user_result == "pending_activation":
            user_doc = frappe.get_doc("User", user_name)
            if user_doc.enabled:
                user_doc.enabled = 0
                user_doc.save(ignore_permissions=True)

    if not dry_run:
        for employee_id, manager_id in manager_graph.items():
            if not manager_id:
                continue
            employee_name = frappe.db.get_value(
                "Employee", {EMPLOYEE_EXTERNAL_ID: employee_id}, "name"
            )
            manager_name = frappe.db.get_value(
                "Employee", {EMPLOYEE_EXTERNAL_ID: manager_id}, "name"
            )
            if not employee_name or not manager_name:
                counts["warnings"].add("Mapped manager or report Employee could not be resolved")
                continue
            if employee_name == manager_name:
                counts["warnings"].add("Self-referencing reports_to link was rejected")
                continue
            try:
                doc = frappe.get_doc("Employee", employee_name)
                if doc.reports_to != manager_name:
                    doc.reports_to = manager_name
                    doc.save(ignore_permissions=True)
            except Exception as exc:
                counts["records_skipped"] += 1
                counts["snapshot_safe"] = False
                counts["warnings"].add(_safe_error(exc))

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
            "Bulk deactivation skipped: full Snapshot, valid rows and exact count were not approved"
        )
        return 0
    maximum = int(_setting(settings, "max_rows", 20000) or 20000)
    if records_read >= maximum:
        counts["warnings"].add("Bulk deactivation skipped: report may be truncated")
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
        employee.status = "Inactive"
        employee.save(ignore_permissions=True)
        if record.user_id and _managed_user(record.user_id):
            frappe.db.set_value("User", record.user_id, "enabled", 0, update_modified=True)
        deactivated += 1
    return deactivated


def _safe_error(exc):
    message = str(exc) or _("Rahkaran synchronization failed.")
    try:
        settings = frappe.get_single("Rahkaran Settings")
        for secret in (settings.get_password("password"), getattr(settings, "username", None)):
            if secret:
                message = message.replace(str(secret), "[redacted]")
    except Exception:
        pass
    return re.sub(
        r"(?i)(cookie|authorization|password|token)\s*[:=]\s*[^,\s;]+",
        r"\1=[redacted]",
        message,
    )[:1000]


def _save_log(log, **values):
    for fieldname, value in values.items():
        if log.meta.has_field(fieldname):
            setattr(log, fieldname, value)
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


def _sync_organization(settings, dry_run):
    if not _setting(settings, "organization_report_path") or not _setting(
        settings, "organization_report_title"
    ):
        return {
            "departments_created": 0,
            "departments_updated": 0,
            "designations_created": 0,
            "designations_updated": 0,
            "organization_skipped": 0,
            "employee_facts": {},
            "ambiguous_employee_facts": set(),
            "department_ids": set(),
            "designation_ids": set(),
            "warnings": ["Organization report path or section title is not configured"],
        }
    section = _read_section(settings, "organization")
    mapping = _mapping(settings, "organization", ORGANIZATION_FIELDS, section["columns"])
    return _upsert_organization(settings, section, mapping, dry_run)


def run_sync(dry_run=False, retry_of=None):
    """Run one manual or scheduled sync while preventing parallel executions."""
    settings = frappe.get_single("Rahkaran Settings")
    lock = frappe.cache().lock("frappe_rahkaran:employee_sync", timeout=3600, blocking_timeout=0)
    if not lock.acquire(blocking=False):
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
                "organization_skipped": 0,
                "employee_facts": {},
                "ambiguous_employee_facts": set(),
                "department_ids": set(),
                "designation_ids": set(),
                "warnings": ["Organization report unavailable: " + _safe_error(exc)],
            }
        try:
            employee_section = _read_section(settings, "employee")
            employee_counts, records_read, snapshot_ids = _sync_employees(
                settings, employee_section, organization, bool(dry_run)
            )
        except Exception as exc:
            # Employee data is the required source; organization sync remains optional.
            raise exc

        employee_counts["employees_deactivated"] = _deactivate_missing(
            settings, records_read, snapshot_ids, employee_counts, bool(dry_run)
        )
        ended = now_datetime()
        warnings = sorted(set(employee_counts["warnings"]) | set(organization.get("warnings", [])))
        created = employee_counts["employees_created"] + employee_counts["users_created"]
        updated = employee_counts["employees_updated"] + employee_counts["users_updated"]
        message = _(
            "Read {0}; Employees created {1}, updated {2}; Users created {3}, updated {4}."
        ).format(
            records_read,
            employee_counts["employees_created"],
            employee_counts["employees_updated"],
            employee_counts["users_created"],
            employee_counts["users_updated"],
        )
        _save_log(
            log,
            status="Success",
            ended_at=ended,
            records_read=records_read,
            records_created=created,
            records_updated=updated,
            records_skipped=employee_counts["records_skipped"]
            + organization["organization_skipped"],
            warning_message="\n".join(warnings),
        )
        _update_settings(
            settings,
            "Dry Run" if dry_run else "Success",
            message,
            "\n".join(warnings),
            sync_at=None if dry_run else ended,
            snapshot_count=records_read if employee_counts["snapshot_safe"] else None,
        )
        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "log": log.name,
            "records_read": records_read,
            **{
                key: value
                for key, value in employee_counts.items()
                if key not in {"warnings", "snapshot_safe"}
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
                }
            },
            "warnings": warnings,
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
