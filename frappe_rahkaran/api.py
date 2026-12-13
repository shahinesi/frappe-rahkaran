import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from frappe_rahkaran.auth.session_manager import get_session, invalidate
from frappe_rahkaran.reporting.report_client import inspect_report
from frappe_rahkaran.sync.service import run_sync


def _require_manager():
	frappe.only_for("System Manager")


def _settings():
	return frappe.get_single("Rahkaran Settings")


def _safe_error(exc):
	return getattr(exc, "message", None) or str(exc) or _("Rahkaran operation failed.")


@frappe.whitelist()
def status():
	_require_manager()
	settings = _settings()
	return {
		"enabled": bool(settings.enabled),
		"base_url": settings.base_url,
		"username": settings.username,
		"connection_status": settings.connection_status,
		"last_successful_login": settings.last_successful_login,
		"session_expires_at": settings.session_expires_at,
		"last_successful_api_request": settings.last_successful_api_request,
		"last_sync_at": settings.last_sync_at,
		"last_sync_status": settings.last_sync_status,
		"last_error": settings.last_error,
	}


@frappe.whitelist()
def test_login():
	_require_manager()
	settings = _settings()
	try:
		get_session(force=True, allow_disabled=True)
		return {"ok": True, "last_successful_login": str(now_datetime())}
	except Exception as exc:
		message = _safe_error(exc)
		settings.db_set(
			{"connection_status": "Error", "last_error": message[:500]},
			update_modified=False,
		)
		return {"ok": False, "error": message[:500]}


@frappe.whitelist()
def connect():
	_require_manager()
	settings = _settings()
	settings.db_set("enabled", 1, update_modified=False)
	try:
		get_session(force=True, allow_disabled=True)
		from frappe_rahkaran.doctype.rahkaran_settings.rahkaran_settings import (
			reconcile_schedule,
		)

		reconcile_schedule(settings)
		return {"ok": True}
	except Exception as exc:
		message = _safe_error(exc)
		settings.db_set(
			{"enabled": 0, "connection_status": "Error", "last_error": message[:500]},
			update_modified=False,
		)
		invalidate()
		from frappe_rahkaran.doctype.rahkaran_settings.rahkaran_settings import (
			reconcile_schedule,
		)

		reconcile_schedule(settings)
		return {"ok": False, "error": message[:500]}


@frappe.whitelist()
def disconnect():
	_require_manager()
	settings = _settings()
	settings.db_set(
		{"enabled": 0, "connection_status": "Not Connected", "session_expires_at": None},
		update_modified=False,
	)
	invalidate()
	from frappe_rahkaran.doctype.rahkaran_settings.rahkaran_settings import reconcile_schedule

	reconcile_schedule(settings)
	return {"ok": True}


@frappe.whitelist()
def test_connection():
	return test_login()


@frappe.whitelist()
def test_report(report_type):
	_require_manager()
	settings = _settings()
	paths = {
		"employee": settings.employee_report_path,
		"organization": settings.organization_report_path,
	}
	if report_type not in paths or not paths[report_type]:
		frappe.throw(_("Configure a report path before testing it."))
	try:
		sections = inspect_report(paths[report_type])
		return {"ok": True, "report_type": report_type, "sections": sections}
	except Exception as exc:
		message = _safe_error(exc)
		settings.db_set("last_error", message[:500], update_modified=False)
		return {"ok": False, "report_type": report_type, "error": message[:500]}


@frappe.whitelist()
def inspect_employee_report():
	return test_report("employee")


@frappe.whitelist()
def inspect_organization_report():
	return test_report("organization")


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
