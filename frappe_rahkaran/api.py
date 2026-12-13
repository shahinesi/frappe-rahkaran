import frappe
from frappe import _
from frappe.utils import cint

from frappe_rahkaran.auth.session_manager import get_session, invalidate
from frappe_rahkaran.client.exceptions import AuthenticationError, ConnectionError, RahkaranError
from frappe_rahkaran.rahkaran.doctype.rahkaran_settings.rahkaran_settings import (
	reconcile_schedule,
)
from frappe_rahkaran.reporting.report_client import inspect_report
from frappe_rahkaran.sync.service import run_sync


def _require_manager():
	frappe.only_for("System Manager")


def _settings():
	return frappe.get_single("Rahkaran Settings")


def _safe_error(exc, settings=None):
	"""Return a useful, credential-free error suitable for Frappe API responses."""
	if isinstance(exc, (AuthenticationError, ConnectionError, RahkaranError)):
		message = str(exc)
	else:
		message = _("Rahkaran operation failed. Review server logs for the safe error type.")
	settings = settings or _settings()
	secrets = [settings.get_password("password"), settings.username]
	try:
		from frappe_rahkaran.auth.session_manager import SESSION_KEY

		session = frappe.cache().get_value(SESSION_KEY)
		if session:
			secrets.append(session.get("cookie"))
	except Exception:
		pass
	for secret in secrets:
		if secret:
			message = message.replace(str(secret), "[redacted]")
	return message[:500]


@frappe.whitelist(methods=["POST"])
def status():
	_require_manager()
	settings = _settings()
	return {
		"enabled": bool(settings.enabled),
		"base_url": settings.base_url,
		"connection_status": settings.connection_status,
		"last_successful_login": settings.last_successful_login,
		"session_expires_at": settings.session_expires_at,
		"last_successful_api_request": settings.last_successful_api_request,
		"last_sync_at": settings.last_sync_at,
		"last_sync_status": settings.last_sync_status,
		"last_error": _safe_error(
			AuthenticationError(settings.last_error), settings
		)
		if settings.last_error
		else "",
	}


@frappe.whitelist(methods=["POST"])
def test_login():
	_require_manager()
	settings = _settings()
	try:
		session = get_session(force=True, allow_disabled=True)
		return {"ok": True, "session_expires_at": session["expires_at"]}
	except Exception as exc:
		message = _safe_error(exc, settings)
		settings.db_set(
			{"connection_status": "Error", "last_error": message},
			update_modified=False,
		)
		return {"ok": False, "error": message}


@frappe.whitelist(methods=["POST"])
def connect():
	_require_manager()
	settings = _settings()
	settings.db_set("enabled", 1, update_modified=False)
	settings.enabled = 1
	invalidate()
	try:
		get_session(force=True)
		reconcile_schedule(settings)
		return {"ok": True}
	except Exception as exc:
		message = _safe_error(exc, settings)
		settings.db_set(
			{"enabled": 0, "connection_status": "Error", "last_error": message},
			update_modified=False,
		)
		settings.enabled = 0
		invalidate()
		reconcile_schedule(settings)
		return {"ok": False, "error": message}


@frappe.whitelist(methods=["POST"])
def disconnect():
	_require_manager()
	settings = _settings()
	settings.db_set(
		{"enabled": 0, "connection_status": "Not Connected", "session_expires_at": None},
		update_modified=False,
	)
	settings.enabled = 0
	invalidate()
	reconcile_schedule(settings)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def test_connection():
	"""Test the verified Rahkaran Login endpoint; no separate ping endpoint is documented."""
	return test_login()


@frappe.whitelist(methods=["POST"])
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
		message = _safe_error(exc, settings)
		settings.db_set("last_error", message, update_modified=False)
		return {"ok": False, "report_type": report_type, "error": message}


@frappe.whitelist(methods=["POST"])
def inspect_employee_report():
	return test_report("employee")


@frappe.whitelist(methods=["POST"])
def inspect_organization_report():
	return test_report("organization")


@frappe.whitelist(methods=["POST"])
def sync(dry_run=0):
	_require_manager()
	return run_sync(dry_run=bool(cint(dry_run)))


@frappe.whitelist(methods=["POST"])
def retry_failed_sync(log_name, dry_run=0):
	_require_manager()
	log = frappe.get_doc("Rahkaran Sync Log", log_name)
	if log.status != "Failed":
		frappe.throw(_("Only a failed synchronization can be retried."))
	return run_sync(dry_run=bool(cint(dry_run)), retry_of=log.name)
