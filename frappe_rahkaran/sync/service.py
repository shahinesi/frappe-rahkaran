import json

import frappe
from frappe import _
from frappe.utils import now_datetime

from frappe_rahkaran.reporting.report_client import select_section

ALLOWED_MAP = {
    "employee_id",
    "first_name",
    "last_name",
    "gender",
    "date_of_birth",
    "date_of_joining",
    "mobile_no",
    "manager_id",
}


def _mapping(settings):
    try:
        mapping = json.loads(settings.employee_field_mapping or "{}")
    except (TypeError, ValueError):
        frappe.throw(_("Employee field mapping must be valid JSON."))
    if not isinstance(mapping, dict) or not {"employee_id", "first_name"}.issubset(mapping):
        frappe.throw(
            _("Configure employee_id and first_name mappings after inspecting the live report.")
        )
    if set(mapping) - ALLOWED_MAP or any(
        not isinstance(value, str) or not value.strip() for value in mapping.values()
    ):
        frappe.throw(_("Employee field mapping contains an unsupported field."))
    return mapping


def _sync_employee_rows(settings, rows, mapping, dry_run):
    seen, created, updated, skipped = set(), 0, 0, 0
    employee_by_external_id = {}
    manager_links = {}
    manager_graph = {}
    if mapping.get("manager_id"):
        for source_row in rows:
            employee_id = source_row.get(mapping["employee_id"])
            manager_id = source_row.get(mapping["manager_id"])
            if isinstance(employee_id, str) and employee_id.strip():
                manager_graph[employee_id.strip()] = (
                    manager_id.strip() if isinstance(manager_id, str) else ""
                )
        for employee_id in manager_graph:
            visited, current = set(), employee_id
            while current and current in manager_graph:
                if current in visited:
                    frappe.throw(_("Rahkaran Employee report contains a reporting cycle."))
                visited.add(current)
                current = manager_graph[current]
    for row in rows:
        external_id = row.get(mapping["employee_id"])
        first_name = row.get(mapping["first_name"])
        # IDs must be strings to preserve leading zeroes; API values are never digit-normalized.
        if (
            not isinstance(external_id, str)
            or not external_id.strip()
            or not isinstance(first_name, str)
            or not first_name.strip()
        ):
            skipped += 1
            continue
        external_id = external_id.strip()
        if external_id in seen:
            skipped += 1
            continue
        seen.add(external_id)
        matches = frappe.get_all(
            "Employee", filters={"custom_rahkaran_employee_id": external_id}, pluck="name", limit=2
        )
        if len(matches) > 1:
            frappe.throw(_("Duplicate Rahkaran employee IDs already exist in ERPNext."))
            continue
        name = matches[0] if matches else None
        data = {
            "custom_rahkaran_employee_id": external_id,
            "first_name": first_name.strip(),
            "company": settings.default_company,
        }
        for target in ALLOWED_MAP - {"employee_id", "first_name", "manager_id"}:
            source = mapping.get(target)
            if source and row.get(source) not in (None, ""):
                data["cell_number" if target == "mobile_no" else target] = row[source]
        account_email = f"{external_id}@{settings.email_domain}"
        user_name = frappe.db.get_value(
            "User", {"username": external_id}, "name"
        ) or frappe.db.get_value("User", {"email": account_email}, "name")
        if not user_name and name:
            user_name = frappe.db.get_value("Employee", name, "user_id")
        data["user_id"] = user_name
        is_new = not name
        if is_new:
            if not settings.default_company:
                frappe.throw(_("Select a default Company before creating Employee records."))
            if (
                not data.get("gender")
                or not data.get("date_of_joining")
                or not data.get("date_of_birth")
            ):
                frappe.throw(
                    _("Map Gender, Date of Birth, and Date of Joining before creating Employees.")
                )
        if dry_run:
            if is_new:
                created += 1
            else:
                updated += 1
            continue
        savepoint = "rahkaran_employee_row"
        frappe.db.savepoint(savepoint)
        try:
            if not user_name:
                user_data = {
                    "doctype": "User",
                    "email": account_email,
                    "username": external_id,
                    "first_name": first_name.strip(),
                    "user_type": "System User",
                    "enabled": 1,
                    "send_welcome_email": 0,
                }
                if data.get("cell_number"):
                    user_data["mobile_no"] = data["cell_number"]
                user = frappe.get_doc(user_data)
                user.insert(ignore_permissions=True, ignore_password_policy=True)
                user_name = user.name
                data["user_id"] = user_name
            else:
                user = frappe.get_doc("User", user_name)
                user.first_name = first_name.strip()
                user.enabled = 1
                if data.get("cell_number"):
                    user.mobile_no = data["cell_number"]
                user.save(ignore_permissions=True)
            if name:
                doc = frappe.get_doc("Employee", name)
                for key, value in data.items():
                    if value is not None:
                        setattr(doc, key, value)
                doc.save(ignore_permissions=True)
            else:
                doc = frappe.get_doc({"doctype": "Employee", **data}).insert(
                    ignore_permissions=True
                )
            employee_by_external_id[external_id] = doc.name
            if mapping.get("manager_id") and isinstance(row.get(mapping["manager_id"]), str):
                manager_links[doc.name] = row[mapping["manager_id"]].strip()
        except Exception:
            frappe.db.rollback(save_point=savepoint)
            skipped += 1
            continue
        if is_new:
            created += 1
        else:
            updated += 1
    if mapping.get("manager_id") and not dry_run:
        for employee_name, manager_id in manager_links.items():
            if not manager_id:
                continue
            manager_name = employee_by_external_id.get(manager_id) or frappe.db.get_value(
                "Employee", {"custom_rahkaran_employee_id": manager_id}, "name"
            )
            if not manager_name:
                skipped += 1
                continue
            employee = frappe.get_doc("Employee", employee_name)
            employee.reports_to = manager_name
            employee.save(ignore_permissions=True)
    if (
        settings.deactivate_missing_employees
        and not dry_run
        and skipped == 0
        and len(seen) == len(rows)
    ):
        for old in frappe.get_all(
            "Employee",
            filters={"status": "Active", "custom_rahkaran_employee_id": ["!=", ""]},
            fields=["name", "custom_rahkaran_employee_id", "user_id"],
        ):
            if old.custom_rahkaran_employee_id not in seen:
                employee = frappe.get_doc("Employee", old.name)
                employee.status = "Inactive"
                employee.save(ignore_permissions=True)
                if old.user_id and frappe.db.exists("User", old.user_id):
                    frappe.db.set_value("User", old.user_id, "enabled", 0)
    return {"created": created, "updated": updated, "skipped": skipped}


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
        mapping = _mapping(settings)
        section = select_section(settings.employee_report_path, settings.employee_report_title)
        columns = {column["name"] for column in section["columns"]}
        if set(mapping.values()) - columns:
            frappe.throw(
                _("Configured source columns do not match the selected live report section.")
            )
        counts = _sync_employee_rows(settings, section["rows"], mapping, bool(dry_run))
        end = now_datetime()
        log.db_set(
            {
                "status": "Success",
                "ended_at": end,
                "records_read": len(section["rows"]),
                "records_created": counts["created"],
                "records_updated": counts["updated"],
                "records_skipped": counts["skipped"],
                "warning_message": (
                    _("{0} records were skipped because validation or mapping failed.").format(
                        counts["skipped"]
                    )
                    if counts["skipped"]
                    else ""
                ),
            },
            update_modified=False,
        )
        settings.db_set(
            {
                "last_sync_at": end,
                "last_sync_status": "Dry Run" if dry_run else "Success",
                "last_sync_error": "",
            },
            update_modified=False,
        )
        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "log": log.name,
            "records_read": len(section["rows"]),
            **counts,
        }
    except Exception as exc:
        message = getattr(exc, "message", None) or _(
            "Rahkaran synchronization failed. See the Error Log for diagnostic details."
        )
        if log:
            log.db_set(
                {
                    "status": "Failed",
                    "ended_at": now_datetime(),
                    "error_message": str(message)[:1000],
                },
                update_modified=False,
            )
        settings.db_set(
            {"last_sync_status": "Failed", "last_sync_error": str(message)[:1000]},
            update_modified=False,
        )
        return {"ok": False, "log": log.name if log else None, "error": str(message)[:1000]}
    finally:
        lock.release()


def sync_if_due():
    settings = frappe.get_single("Rahkaran Settings")
    if not settings.enabled or not settings.sync_enabled or not settings.sync_interval_minutes:
        return
    if (
        not settings.last_sync_at
        or (now_datetime() - settings.last_sync_at).total_seconds()
        >= int(settings.sync_interval_minutes) * 60
    ):
        return run_sync()
