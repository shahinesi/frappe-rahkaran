"""Mapping-driven, idempotent Rahkaran report synchronization.

Source column names are deliberately not built into this module. Configure each
mapping only after inspecting the corresponding live report in Rahkaran Settings.
"""

import json
import re

import frappe
from frappe import _
from frappe.utils import now_datetime

from frappe_rahkaran.reporting.report_client import read_report

EMPLOYEE_FIELDS = {
    "employee_id",
    "employee_number",
    "national_id",
    "full_name",
    "first_name",
    "last_name",
    "mobile_no",
    "gender",
    "date_of_birth",
    "date_of_joining",
    "status",
    "employment_type",
    "department_id",
    "department_name",
    "designation_id",
    "designation_name",
    "manager_id",
}
ORG_FIELDS = {
    "department_id",
    "department_name",
    "parent_department_id",
    "designation_id",
    "designation_name",
}
NATIONAL_ID_RE = re.compile(r"^[0-9]{10}$")


def _json_object(value, label):
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, json.JSONDecodeError):
        frappe.throw(_("{0} must contain valid JSON.").format(label))
    if not isinstance(parsed, dict):
        frappe.throw(_("{0} must be a JSON object.").format(label))
    return parsed


def _settings_list(value, label):
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, json.JSONDecodeError):
        frappe.throw(_("{0} must contain a JSON list.").format(label))
    if not isinstance(parsed, list) or any(not isinstance(item, (str, int)) for item in parsed):
        frappe.throw(_("{0} must contain a JSON list of values.").format(label))
    return {str(item).strip().casefold() for item in parsed if str(item).strip()}


def _section(settings, report_type):
    path_field = f"{report_type}_report_path"
    title_field = f"{report_type}_report_title"
    path = (getattr(settings, path_field, None) or "").strip()
    title = (getattr(settings, title_field, None) or "").strip()
    if not path or not title:
        frappe.throw(
            _("Configure and verify the {0} report path and section title first.").format(
                report_type
            )
        )
    sections = read_report(path)
    selected = [section for section in sections if section.get("title") == title]
    if len(selected) != 1:
        frappe.throw(
            _("The configured {0} report section was not found uniquely.").format(report_type)
        )
    section = selected[0]
    if not isinstance(section.get("rows"), list) or not isinstance(section.get("columns"), list):
        frappe.throw(_("The {0} report structure is invalid.").format(report_type))
    return section


def _mapping(settings, report_type, allowed, columns, required=()):
    value = getattr(settings, f"{report_type}_field_mapping", None)
    mapping = _json_object(value, _("{0} Field Mapping").format(report_type.title()))
    if set(mapping) - allowed:
        frappe.throw(_("Unsupported {0} mapping target.").format(report_type.title()))
    available = {column.get("name") for column in columns if isinstance(column, dict)}
    for target, source in mapping.items():
        if not isinstance(source, str) or source not in available:
            frappe.throw(
                _("The source column for {0} is absent from the current report.").format(target)
            )
    missing = set(required) - mapping.keys()
    if missing:
        frappe.throw(_("Configure mappings for: {0}.").format(", ".join(sorted(missing))))
    return mapping


def _value(row, mapping, target):
    source = mapping.get(target)
    value = row.get(source) if source else None
    return value.strip() if isinstance(value, str) else value


def _normalized_id(value):
    if value in (None, ""):
        return ""
    # Preserve string values as supplied, including leading zeroes.
    return str(value).strip()


def _find_one(doctype, filters, label):
    names = frappe.get_all(doctype, filters=filters, pluck="name", limit=2)
    if len(names) > 1:
        frappe.throw(
            _("More than one {0} matches the configured Rahkaran identifier.").format(label)
        )
    return names[0] if names else None


def _upsert_named(doctype, id_field, external_id, title_field, title, extra=None, dry_run=False):
    if not external_id or not title:
        return "skipped"
    name = _find_one(doctype, {id_field: external_id}, doctype)
    if not name:
        name = _find_one(doctype, {title_field: title}, doctype)
        if name:
            frappe.throw(
                _("The {0} name already exists without the matching Rahkaran identifier.").format(
                    doctype
                )
            )
    data = {title_field: title, id_field: external_id, **(extra or {})}
    if dry_run:
        return "updated" if name else "created"
    if name:
        doc = frappe.get_doc(doctype, name)
        for field, value in data.items():
            if value not in (None, ""):
                setattr(doc, field, value)
        doc.save(ignore_permissions=True)
        return "updated"
    frappe.get_doc({"doctype": doctype, **data}).insert(ignore_permissions=True)
    return "created"


def _sync_organization(settings, dry_run):
    section = _section(settings, "organization")
    mapping = _mapping(settings, "organization", ORG_FIELDS, section["columns"])
    rows = section["rows"]
    if len(rows) >= int(settings.max_rows or 20000):
        frappe.throw(_("Organization report reached the row limit; snapshot may be truncated."))
    departments_created = departments_updated = designations_created = designations_updated = (
        skipped
    ) = 0
    department_rows = {}
    department_parents = set()
    for row in rows:
        dept_id = _normalized_id(_value(row, mapping, "department_id"))
        dept_name = _value(row, mapping, "department_name")
        parent_id = _normalized_id(_value(row, mapping, "parent_department_id"))
        if dept_id and dept_name:
            if dept_id in department_rows and department_rows[dept_id] != (dept_name, parent_id):
                frappe.throw(_("Organization report contains conflicting Department identifiers."))
            department_rows[dept_id] = (dept_name, parent_id)
            if parent_id:
                department_parents.add(parent_id)
    # Reject cycles before writing any tree links.
    for dept_id in department_rows:
        visited, current = set(), dept_id
        while current and current in department_rows:
            if current in visited:
                frappe.throw(_("Organization report contains a Department cycle."))
            visited.add(current)
            current = department_rows[current][1]
    # Parent-first passes; unresolved parents are not silently attached to root.
    pending = dict(department_rows)
    while pending:
        progress = False
        for dept_id, (dept_name, parent_id) in list(pending.items()):
            parent_name = None
            if parent_id:
                parent_name = (
                    "DRY-RUN-PARENT"
                    if dry_run
                    else frappe.db.get_value(
                        "Department", {"custom_rahkaran_department_id": parent_id}, "name"
                    )
                )
                if not parent_name and parent_id in pending:
                    continue
                if not parent_name:
                    skipped += 1
                    pending.pop(dept_id)
                    progress = True
                    continue
            try:
                status = _upsert_named(
                    "Department",
                    "custom_rahkaran_department_id",
                    dept_id,
                    "department_name",
                    dept_name,
                    {
                        "company": settings.default_company,
                        "parent_department": parent_name,
                        "is_group": int(dept_id in department_parents),
                    },
                    dry_run,
                )
                departments_created += status == "created"
                departments_updated += status == "updated"
                pending.pop(dept_id)
                progress = True
            except Exception:
                skipped += 1
                pending.pop(dept_id)
                progress = True
        if not progress:
            frappe.throw(_("Organization report has unresolved Department parent relationships."))
    for row in rows:
        designation_id = _normalized_id(_value(row, mapping, "designation_id"))
        designation_name = _value(row, mapping, "designation_name")
        if designation_id and designation_name:
            try:
                status = _upsert_named(
                    "Designation",
                    "custom_rahkaran_designation_id",
                    designation_id,
                    "designation_name",
                    designation_name,
                    dry_run=dry_run,
                )
                designations_created += status == "created"
                designations_updated += status == "updated"
            except Exception:
                skipped += 1
    return {
        "departments_created": departments_created,
        "departments_updated": departments_updated,
        "designations_created": designations_created,
        "designations_updated": designations_updated,
        "organization_skipped": skipped,
    }


def _employee_status(raw, active_values, inactive_values):
    if raw is None:
        return None
    value = str(raw).strip().casefold()
    if value in active_values:
        return "Active"
    if value in inactive_values:
        return "Inactive"
    return None


def _validate_manager_graph(rows, mapping):
    if not mapping.get("manager_id"):
        return {}
    graph = {}
    for row in rows:
        employee_id = _normalized_id(_value(row, mapping, "employee_id"))
        manager_id = _normalized_id(_value(row, mapping, "manager_id"))
        if employee_id:
            if employee_id in graph and graph[employee_id] != manager_id:
                frappe.throw(_("The report has conflicting manager links for one Employee."))
            graph[employee_id] = manager_id
    for employee_id in graph:
        current, visited = employee_id, set()
        while current and current in graph:
            if current in visited:
                frappe.throw(_("The employee report contains a manager cycle."))
            visited.add(current)
            current = graph[current]
    return graph


def _employee_doc_data(row, mapping, settings, status):
    full_name = _value(row, mapping, "full_name")
    first_name = _value(row, mapping, "first_name")
    if not first_name and full_name:
        first_name = str(
            full_name
        ).strip()  # Preserve the full name; do not guess token boundaries.
    if not first_name:
        return None
    data = {"first_name": first_name, "company": settings.default_company, "status": status}
    optional = {
        "last_name": "last_name",
        "employee_number": "employee_number",
        "cell_number": "mobile_no",
        "gender": "gender",
        "date_of_birth": "date_of_birth",
        "date_of_joining": "date_of_joining",
        "employment_type": "employment_type",
        "department": "department_name",
        "designation": "designation_name",
    }
    for field, target in optional.items():
        value = _value(row, mapping, target)
        if value not in (None, ""):
            data[field] = value
    links = (
        (
            "department",
            "department_id",
            "department_name",
            "Department",
            "custom_rahkaran_department_id",
            "department_name",
        ),
        (
            "designation",
            "designation_id",
            "designation_name",
            "Designation",
            "custom_rahkaran_designation_id",
            "designation_name",
        ),
    )
    for field, id_key, name_key, doctype, id_field, label_field in links:
        external_id = _normalized_id(_value(row, mapping, id_key))
        title = _value(row, mapping, name_key)
        if external_id:
            linked_name = frappe.db.get_value(doctype, {id_field: external_id}, "name")
            if not linked_name:
                raise ValueError(f"Mapped {doctype} identifier is not synchronized")
            data[field] = linked_name
        elif title and name_key in mapping:
            linked_name = frappe.db.get_value(doctype, {label_field: title}, "name")
            if not linked_name:
                raise ValueError(f"Mapped {doctype} name does not exist")
            data[field] = linked_name
    return data


def _upsert_user(national_id, full_name, mobile, enabled, settings, dry_run):
    if not NATIONAL_ID_RE.fullmatch(national_id):
        return None, "invalid_national_id"
    domain = (settings.email_domain or "").strip().lstrip("@").lower()
    if not domain or any(c in domain for c in " /\\@"):
        return None, "invalid_email_domain"
    email = f"{national_id}@{domain}"
    name_user = frappe.db.get_value("User", {"username": national_id}, "name")
    email_user = frappe.db.get_value("User", {"email": email}, "name")
    if name_user and email_user and name_user != email_user:
        return None, "user_identity_conflict"
    user_name = name_user or email_user
    if dry_run:
        return user_name or email, "updated" if user_name else "created"
    if user_name:
        doc = frappe.get_doc("User", user_name)
        if not doc.get("custom_rahkaran_managed"):
            return None, "user_not_managed"
        doc.first_name = full_name
        if mobile:
            doc.mobile_no = mobile
        doc.enabled = int(bool(enabled and doc.enabled))
        doc.custom_rahkaran_managed = 1
        doc.save(ignore_permissions=True)
        return doc.name, "updated_pending_activation" if enabled and not doc.enabled else "updated"
    can_activate = bool(enabled and settings.smtp_verified and settings.send_welcome_email)
    doc = frappe.get_doc(
        {
            "doctype": "User",
            "email": email,
            "username": national_id,
            "first_name": full_name,
            "mobile_no": mobile or None,
            "user_type": "System User",
            "enabled": int(bool(enabled and can_activate)),
            "custom_rahkaran_managed": 1,
            "send_welcome_email": int(can_activate),
        }
    )
    doc.insert(ignore_permissions=True, ignore_mandatory=True)
    if not enabled:
        return doc.name, "created_inactive"
    return doc.name, "created" if can_activate else "pending_activation"


def _sync_employees(settings, dry_run):
    section = _section(settings, "employee")
    mapping = _mapping(
        settings, "employee", EMPLOYEE_FIELDS, section["columns"], required=("employee_id",)
    )
    rows = section["rows"]
    limit = int(settings.max_rows or 20000)
    if len(rows) >= limit:
        frappe.throw(_("Employee report reached the row limit; snapshot may be truncated."))
    manager_graph = _validate_manager_graph(rows, mapping)
    active = _settings_list(settings.active_status_values, _("Active Status Values"))
    inactive = _settings_list(settings.inactive_status_values, _("Inactive Status Values"))
    if active & inactive:
        frappe.throw(_("A status value cannot be both active and inactive."))
    counts = {
        "employees_created": 0,
        "employees_updated": 0,
        "users_created": 0,
        "users_updated": 0,
        "users_pending_activation": 0,
        "users_inactive": 0,
        "skipped": 0,
    }
    warnings, seen, snapshot_ids = set(), set(), set()
    for row in rows:
        external_id = _normalized_id(_value(row, mapping, "employee_id"))
        if not external_id or external_id in seen:
            counts["skipped"] += 1
            warnings.add("Missing or duplicate Rahkaran employee ID")
            continue
        seen.add(external_id)
        snapshot_ids.add(external_id)
        raw_status = _value(row, mapping, "status")
        status = _employee_status(raw_status, active, inactive)
        if status is None:
            counts["skipped"] += 1
            warnings.add("Unmapped employee status; row was not changed")
            continue
        name = _find_one("Employee", {"custom_rahkaran_employee_id": external_id}, "Employee")
        data = _employee_doc_data(row, mapping, settings, status)
        if not data:
            counts["skipped"] += 1
            warnings.add("Employee name or verified hire date is missing")
            continue
        national_id = _normalized_id(_value(row, mapping, "national_id"))
        mobile = _value(row, mapping, "mobile_no")
        if dry_run:
            counts["employees_updated" if name else "employees_created"] += 1
        else:
            frappe.db.savepoint("rahkaran_employee_row")
            try:
                if name:
                    doc = frappe.get_doc("Employee", name)
                    for key, value in data.items():
                        if value not in (None, ""):
                            setattr(doc, key, value)
                    doc.custom_rahkaran_employee_id = external_id
                    doc.save(ignore_permissions=True)
                    counts["employees_updated"] += 1
                else:
                    if not data.get("date_of_joining"):
                        raise ValueError("Verified Date of Joining is required for new Employee")
                    if not settings.default_company:
                        raise ValueError("Default Company is not configured")
                    doc = frappe.get_doc(
                        {"doctype": "Employee", **data, "custom_rahkaran_employee_id": external_id}
                    )
                    # Do not invent gender or birth date; keep the verified joining date mandatory.
                    doc.insert(ignore_permissions=True, ignore_mandatory=True)
                    counts["employees_created"] += 1
            except Exception:
                frappe.db.rollback(save_point="rahkaran_employee_row")
                counts["skipped"] += 1
                warnings.add("Employee failed ERPNext validation")
                continue
        full_name = _value(row, mapping, "full_name") or " ".join(
            filter(None, [data.get("first_name"), data.get("last_name")])
        )
        if national_id:
            frappe.db.savepoint("rahkaran_user_row")
            try:
                user_id, result = _upsert_user(
                    national_id, str(full_name), mobile, status == "Active", settings, dry_run
                )
                if result == "created":
                    counts["users_created"] += 1
                elif result == "updated":
                    counts["users_updated"] += 1
                elif result == "updated_pending_activation":
                    counts["users_updated"] += 1
                    counts["users_pending_activation"] += 1
                elif result == "pending_activation":
                    counts["users_created"] += 1
                    counts["users_pending_activation"] += 1
                elif result == "created_inactive":
                    counts["users_created"] += 1
                elif result:
                    counts["skipped"] += 1
                    warnings.add(result)
                if user_id and status == "Inactive":
                    counts["users_inactive"] += 1
                if user_id and not dry_run:
                    employee_name = _find_one(
                        "Employee", {"custom_rahkaran_employee_id": external_id}, "Employee"
                    )
                    if employee_name:
                        employee_doc = frappe.get_doc("Employee", employee_name)
                        if employee_doc.user_id != user_id:
                            employee_doc.user_id = user_id
                            employee_doc.save(ignore_permissions=True)
            except Exception:
                frappe.db.rollback(save_point="rahkaran_user_row")
                counts["skipped"] += 1
                warnings.add("User provisioning failed; employee record was retained")
    if manager_graph and not dry_run:
        for employee_id, manager_id in manager_graph.items():
            if not manager_id:
                continue
            employee_name = frappe.db.get_value(
                "Employee", {"custom_rahkaran_employee_id": employee_id}, "name"
            )
            manager_name = frappe.db.get_value(
                "Employee", {"custom_rahkaran_employee_id": manager_id}, "name"
            )
            if not employee_name or not manager_name:
                warnings.add("A mapped manager or employee could not be resolved")
                continue
            if employee_name == manager_name:
                warnings.add("A self-referencing manager link was skipped")
                continue
            try:
                frappe.db.savepoint("rahkaran_manager_link")
                employee_doc = frappe.get_doc("Employee", employee_name)
                if employee_doc.reports_to != manager_name:
                    employee_doc.reports_to = manager_name
                    employee_doc.save(ignore_permissions=True)
            except Exception:
                frappe.db.rollback(save_point="rahkaran_manager_link")
                warnings.add("A mapped manager relationship failed Employee validation")
    # Mass deactivation requires two independent approvals and a known, exact snapshot size.
    deactivated = 0
    approved = getattr(settings, "approved_snapshot_row_count", None)
    try:
        approved_count_matches = approved not in (None, "") and int(approved) == len(rows)
    except (TypeError, ValueError):
        approved_count_matches = False
    full = bool(settings.full_snapshot_verified) and approved_count_matches
    if (
        not dry_run
        and full
        and counts["skipped"] == 0
        and len(snapshot_ids) == len(rows)
        and all(_employee_status(_value(r, mapping, "status"), active, inactive) for r in rows)
    ):
        for record in frappe.get_all(
            "Employee",
            filters={"custom_rahkaran_employee_id": ["is", "set"], "status": "Active"},
            fields=["name", "custom_rahkaran_employee_id"],
        ):
            name, external_id = record.name, record.custom_rahkaran_employee_id
            if external_id not in snapshot_ids:
                frappe.db.set_value("Employee", name, "status", "Inactive", update_modified=True)
                user = frappe.db.get_value("Employee", name, "user_id")
                if user and frappe.db.get_value("User", user, "custom_rahkaran_managed"):
                    frappe.db.set_value("User", user, "enabled", 0, update_modified=True)
                deactivated += 1
    elif not dry_run:
        warnings.add("Bulk deactivation skipped: full snapshot and approved row count not verified")
    counts["deactivated"] = deactivated
    counts["warnings"] = sorted(warnings)
    return counts, len(rows)


def _safe_error(exc):
    # HTTP and mapping errors are sanitized upstream; never include connection credentials.
    text = str(exc)
    settings = frappe.get_single("Rahkaran Settings")
    for secret in (settings.get_password("password"), getattr(settings, "username", None)):
        if secret:
            text = text.replace(str(secret), "[redacted]")
    return text[:1000]


def _save_log(log, **values):
    for key, value in values.items():
        setattr(log, key, value)
    log.save(ignore_permissions=True)


def run_sync(dry_run=False, retry_of=None):
    settings = frappe.get_single("Rahkaran Settings")
    lock = frappe.cache().lock("frappe_rahkaran:sync", timeout=3600, blocking_timeout=0)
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
        organization = {
            "departments_created": 0,
            "departments_updated": 0,
            "designations_created": 0,
            "designations_updated": 0,
            "organization_skipped": 0,
        }
        try:
            organization = _sync_organization(settings, bool(dry_run))
        except Exception as exc:
            organization["organization_warning"] = _safe_error(exc)
        counts, records_read = _sync_employees(settings, bool(dry_run))
        ended = now_datetime()
        warnings = counts.pop("warnings", [])
        if organization.get("organization_warning"):
            warnings.append(
                "Organization sync unavailable: " + organization["organization_warning"]
            )
        created = counts["employees_created"] + counts["users_created"]
        updated = counts["employees_updated"] + counts["users_updated"]
        _save_log(
            log,
            status="Success",
            ended_at=ended,
            records_read=records_read,
            records_created=created,
            records_updated=updated,
            records_skipped=counts["skipped"] + organization["organization_skipped"],
            warning_message="\n".join(warnings),
        )
        settings.last_sync_at = ended
        settings.last_sync_status = "Dry Run" if dry_run else "Success"
        settings.last_sync_error = "\n".join(warnings)[:1000]
        settings.save(ignore_permissions=True)
        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "log": log.name,
            "records_read": records_read,
            **counts,
            **organization,
        }
    except Exception as exc:
        message = _safe_error(exc)
        if log:
            _save_log(log, status="Failed", ended_at=now_datetime(), error_message=message)
        settings.last_sync_status = "Failed"
        settings.last_sync_error = message
        settings.save(ignore_permissions=True)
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
            frappe.logger("frappe_rahkaran").warning("Could not release the expired sync lock")


def run_scheduled_sync():
    """Scheduler entry point; manual runs use run_sync directly."""
    settings = frappe.get_single("Rahkaran Settings")
    if not settings.enabled or not settings.sync_enabled:
        return {"ok": True, "skipped": True, "reason": "scheduled synchronization disabled"}
    return run_sync(dry_run=False)
