import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from frappe_rahkaran.auth.session_manager import get_session, invalidate
from frappe_rahkaran.client.http_client import validate_base_url
from frappe_rahkaran.reporting.report_client import inspect_report
from frappe_rahkaran.sync.service import run_sync


def _require_manager():
    frappe.only_for("System Manager")


@frappe.whitelist()
def status():
    _require_manager()
    settings = frappe.get_single("Rahkaran Settings")
    return {
        "enabled": bool(settings.enabled),
        "base_url": settings.base_url,
        "username": settings.username,
        "connection_status": settings.connection_status,
        "last_successful_login": settings.last_successful_login,
        "session_expires_at": settings.session_expires_at,
        "last_successful_api_request": settings.last_successful_api_request,
        "last_sync_at": settings.last_sync_at,
        "last_error": settings.last_error,
    }


@frappe.whitelist()
def test_login():
    _require_manager()
    settings = frappe.get_single("Rahkaran Settings")
    try:
        get_session(force=True, allow_disabled=True)
        return {
            "ok": True,
            "connection_status": "Connected",
            "last_successful_login": str(now_datetime()),
        }
    except Exception as exc:
        settings.db_set(
            {
                "connection_status": "Error",
                "last_error": getattr(exc, "message", None) or _("Rahkaran login failed."),
            },
            update_modified=False,
        )
        return {"ok": False, "error": getattr(exc, "message", None) or _("Rahkaran login failed.")}


@frappe.whitelist()
def disconnect():
    _require_manager()
    settings = frappe.get_single("Rahkaran Settings")
    settings.db_set(
        {"enabled": 0, "connection_status": "Not Connected", "session_expires_at": None},
        update_modified=False,
    )
    invalidate()
    return {"ok": True}


@frappe.whitelist()
def connect():
    _require_manager()
    settings = frappe.get_single("Rahkaran Settings")
    settings.db_set("enabled", 1, update_modified=False)
    try:
        get_session(force=True, allow_disabled=True)
        return {"ok": True}
    except Exception as exc:
        settings.db_set(
            {
                "connection_status": "Error",
                "last_error": getattr(exc, "message", None) or _("Rahkaran login failed."),
            },
            update_modified=False,
        )
        return {"ok": False, "error": getattr(exc, "message", None) or _("Rahkaran login failed.")}


@frappe.whitelist()
def inspect_employee_report():
    _require_manager()
    settings = frappe.get_single("Rahkaran Settings")
    sections = inspect_report(settings.employee_report_path)
    settings.db_set("last_successful_api_request", now_datetime(), update_modified=False)
    return sections


@frappe.whitelist()
def inspect_organization_report():
    _require_manager()
    settings = frappe.get_single("Rahkaran Settings")
    sections = inspect_report(settings.organization_report_path)
    settings.db_set("last_successful_api_request", now_datetime(), update_modified=False)
    return sections


@frappe.whitelist()
def test_connection():
    _require_manager()
    settings = frappe.get_single("Rahkaran Settings")
    validate_base_url(settings.base_url)
    get_session(force=True)
    return {"ok": True}


@frappe.whitelist()
def sync(dry_run=0):
    _require_manager()
    return run_sync(dry_run=bool(cint(dry_run)))


@frappe.whitelist()
def retry_failed_sync(log_name, dry_run=0):
    _require_manager()
    log = frappe.get_doc("Rahkaran Sync Log", log_name)
    if log.status != "Failed":
        frappe.throw(_("Only a failed synchronization can be retried."))
    return run_sync(dry_run=bool(cint(dry_run)), retry_of=log.name)
