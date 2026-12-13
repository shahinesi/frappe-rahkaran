import json
import re
from datetime import time

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from frappe_rahkaran.client.exceptions import ConnectionError

REPORT_PATH_PATTERN = re.compile(r"^/DataSources/[A-Za-z0-9][A-Za-z0-9._/-]*$")
DOMAIN_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
CRON_PATTERN = re.compile(r"^[0-9*/,-]+\s+[0-9*/,-]+\s+[0-9*/,-]+\s+[0-9*/,-]+\s+[0-9*/,-]+$")
SCHEDULE_JOB_NAME = "Rahkaran Employee Sync"


def validate_base_url(value):
	from urllib.parse import urlsplit

	url = urlsplit((value or "").strip())
	if (
		url.scheme != "https"
		or not url.hostname
		or url.username
		or url.password
		or url.query
		or url.fragment
		or url.path not in ("", "/")
	):
		raise ConnectionError(_("Base URL must be a valid HTTPS URL without embedded credentials."))
	try:
		if url.port and not 1 <= url.port <= 65535:
			raise ValueError
	except ValueError as exc:
		raise ConnectionError(_("Base URL port is invalid.")) from exc
	return f"https://{url.netloc}"


def validate_report_path(value):
	path = (value or "").strip()
	if (
		len(path) > 255
		or not REPORT_PATH_PATTERN.fullmatch(path)
		or "//" in path
		or any(part in (".", "..") for part in path.split("/"))
	):
		frappe.throw(_("Report path must be a valid /DataSources path."))
	return path


def _validate_json_object(raw_value, label):
	if not raw_value:
		return {}
	try:
		value = json.loads(raw_value)
	except (TypeError, ValueError):
		frappe.throw(_("{0} must contain valid JSON.").format(label))
	if not isinstance(value, dict):
		frappe.throw(_("{0} must be a JSON object.").format(label))
	return value


class RahkaranSettings(Document):
	def validate(self):
		self.base_url = validate_base_url(self.base_url)
		self.timeout_seconds = max(5, min(cint(self.timeout_seconds or 10), 120))
		self.report_timeout_seconds = max(5, min(cint(self.report_timeout_seconds or 30), 180))
		self.session_ttl_minutes = max(1, min(cint(self.session_ttl_minutes or 30), 180))
		self.renew_before_seconds = max(
			0, min(cint(self.renew_before_seconds or 60), self.session_ttl_minutes * 60 - 1)
		)
		self.max_rows = max(1, min(cint(self.max_rows or 20000), 20000))
		self.interval_value = max(1, min(cint(self.interval_value or 1), 365))
		self.monthly_day = max(1, min(cint(self.monthly_day or 1), 31))
		if self.login_method != "SessionLogin":
			frappe.throw(_("Only the verified SessionLogin method is currently available."))
		if self.employee_report_path:
			self.employee_report_path = validate_report_path(self.employee_report_path)
		if self.organization_report_path:
			self.organization_report_path = validate_report_path(self.organization_report_path)
		_validate_json_object(self.employee_field_mapping, _("Employee Field Mapping"))
		_validate_json_object(self.organization_field_mapping, _("Organization Field Mapping"))
		for fieldname, label in (
			("active_status_values", _("Active Status Values")),
			("inactive_status_values", _("Inactive Status Values")),
		):
			try:
				status_values = json.loads(self.get(fieldname) or "[]")
			except (TypeError, ValueError):
				frappe.throw(_("{0} must be a JSON array.").format(label))
			if not isinstance(status_values, list) or any(
				not isinstance(value, str) for value in status_values
			):
				frappe.throw(_("{0} must be a JSON array of strings.").format(label))
		if not DOMAIN_PATTERN.fullmatch(self.email_domain or "") or ".." in self.email_domain:
			frappe.throw(_("Email Domain is invalid."))
		if self.default_company and not frappe.db.exists("Company", self.default_company):
			frappe.throw(_("Company must link to an existing Company."))
		if self.schedule_type == "Custom Cron" and not self.custom_cron:
			frappe.throw(_("Custom Cron is required for this schedule type."))
		if self.schedule_type == "Custom Cron" and not CRON_PATTERN.fullmatch(
			self.custom_cron.strip()
		):
			frappe.throw(_("Custom Cron must contain five numeric cron fields."))
		if self.schedule_type == "Custom Cron":
			try:
				from croniter import croniter
			except ImportError:
				frappe.throw(_("Custom Cron validation requires the scheduler's croniter library."))
			if not croniter.is_valid(self.custom_cron.strip()):
				frappe.throw(_("Custom Cron expression is invalid."))
		if self.schedule_type == "Daily":
			try:
				time.fromisoformat(str(self.daily_time or "00:00:00"))
			except ValueError:
				frappe.throw(_("Daily Time must be a valid time."))
		if self.timezone:
			site_timezone = frappe.db.get_single_value("System Settings", "time_zone")
			if not site_timezone or self.timezone != site_timezone:
				frappe.throw(
					_(
						"Scheduled synchronization uses the site timezone; "
						"configure that timezone in System Settings."
					)
				)
		if self.full_snapshot_verified:
			self.approved_snapshot_row_count = cint(self.approved_snapshot_row_count)
			if not 1 <= self.approved_snapshot_row_count <= self.max_rows:
				frappe.throw(_("Approved snapshot row count must be between 1 and Maximum Rows."))
		if self.send_welcome_email and not self.smtp_verified:
			frappe.throw(_("Verify outgoing email before enabling welcome messages."))

	def on_update(self):
		# A saved configuration may have changed credentials. Drop all in-memory sessions.
		from frappe_rahkaran.auth.session_manager import invalidate

		invalidate()
		reconcile_schedule(self)


def _cron_for(settings):
	if settings.schedule_type == "Custom Cron":
		return settings.custom_cron.strip()
	if settings.schedule_type == "Daily":
		hours, minutes = str(settings.daily_time or "00:00:00").split(":")[:2]
		return f"{int(minutes)} {int(hours)} * * *"
	if settings.schedule_type == "Weekly":
		weekdays = {
			"Monday": 1, "Tuesday": 2, "Wednesday": 3, "Thursday": 4,
			"Friday": 5, "Saturday": 6, "Sunday": 0,
		}
		return f"0 0 * * {weekdays.get(settings.weekly_day, 0)}"
	if settings.schedule_type == "Monthly":
		return f"0 0 {int(settings.monthly_day or 1)} * *"
	value = int(settings.interval_value or 1)
	if settings.interval_unit == "Minutes":
		return f"*/{value} * * * *"
	if settings.interval_unit == "Days":
		return f"0 0 */{value} * *"
	return f"0 */{value} * * *"


def reconcile_schedule(settings=None):
	"""Keep one per-site standard Scheduled Job Type in sync with Settings."""
	if not getattr(frappe.local, "site", None):
		return
	settings = settings or frappe.get_single("Rahkaran Settings")
	if not frappe.db.exists("DocType", "Scheduled Job Type"):
		return
	method = "frappe_rahkaran.sync.service.run_scheduled_sync"
	if frappe.db.exists("Scheduled Job Type", method):
		job = frappe.get_doc("Scheduled Job Type", method)
	else:
		job = frappe.get_doc({"doctype": "Scheduled Job Type", "method": method})
	job.frequency = "Cron"
	job.cron_format = _cron_for(settings)
	job.stopped = 0 if settings.enabled and settings.sync_enabled else 1
	if job.is_new():
		job.insert(ignore_permissions=True)
	else:
		job.save(ignore_permissions=True)
