import json
import re
from datetime import time
from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

REPORT_PATH_PATTERN = re.compile(r"^/DataSources/[A-Za-z0-9][A-Za-z0-9._/-]*$")
DOMAIN_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
SCHEDULE_JOB_METHOD = "frappe_rahkaran.sync.service.run_scheduled_sync"


def validate_base_url(value):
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
		frappe.throw(_("Base URL must be a valid HTTPS URL without embedded credentials."))
	try:
		if url.port and not 1 <= url.port <= 65535:
			frappe.throw(_("Base URL port is invalid."))
	except ValueError:
		frappe.throw(_("Base URL port is invalid."))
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


def _parse_json(value, label, expected_type):
	if not value:
		return expected_type()
	try:
		parsed = json.loads(value)
	except (TypeError, ValueError):
		frappe.throw(_("{0} must contain valid JSON.").format(label))
	if not isinstance(parsed, expected_type):
		frappe.throw(_("{0} has the wrong JSON structure.").format(label))
	return parsed


def _validate_mapping(value, label):
	mapping = _parse_json(value, label, dict)
	if any(
		not isinstance(target, str) or not isinstance(source, str)
		for target, source in mapping.items()
	):
		frappe.throw(_("{0} must map text field names to exact report column names.").format(label))


def _validate_status_values(value, label):
	values = _parse_json(value, label, list)
	if any(not isinstance(item, str) for item in values):
		frappe.throw(_("{0} must be a JSON array of strings.").format(label))
	if len({item.strip().casefold() for item in values}) != len(values):
		frappe.throw(_("{0} cannot contain duplicate values.").format(label))


def _cron_for(settings):
	if settings.schedule_type == "Custom Cron":
		return (settings.custom_cron or "").strip()
	if settings.schedule_type == "Daily":
		hours, minutes = str(settings.daily_time or "00:00:00").split(":")[:2]
		return f"{int(minutes)} {int(hours)} * * *"
	if settings.schedule_type == "Weekly":
		weekdays = {
			"Sunday": 0,
			"Monday": 1,
			"Tuesday": 2,
			"Wednesday": 3,
			"Thursday": 4,
			"Friday": 5,
			"Saturday": 6,
		}
		hours, minutes = str(settings.daily_time or "00:00:00").split(":")[:2]
		return f"{int(minutes)} {int(hours)} * * {weekdays.get(settings.weekly_day, 0)}"
	if settings.schedule_type == "Monthly":
		hours, minutes = str(settings.daily_time or "00:00:00").split(":")[:2]
		return f"{int(minutes)} {int(hours)} {int(settings.monthly_day or 1)} * *"
	value = int(settings.interval_value or 1)
	if settings.interval_unit == "Minutes":
		return f"*/{value} * * * *"
	if settings.interval_unit == "Days":
		return f"0 0 */{value} * *"
	return f"0 */{value} * * *"


def reconcile_schedule(settings=None):
	"""Maintain one standard Scheduled Job Type whose schedule follows the Settings DocType."""
	if not getattr(frappe.local, "site", None):
		return
	settings = settings or frappe.get_single("Rahkaran Settings")
	if not frappe.db.exists("DocType", "Scheduled Job Type"):
		return
	lock = frappe.cache().lock(
		f"frappe_rahkaran:schedule:{frappe.local.site}", timeout=60, blocking_timeout=15
	)
	if not lock.acquire(blocking=True):
		frappe.throw(_("Could not acquire the schedule update lock."))
	try:
		job_names = frappe.get_all(
			"Scheduled Job Type",
			filters={"method": SCHEDULE_JOB_METHOD},
			pluck="name",
			order_by="creation asc, name asc",
		)
		job_name = job_names[0] if job_names else None
		job = (
			frappe.get_doc("Scheduled Job Type", job_name)
			if job_name
			else frappe.get_doc({"doctype": "Scheduled Job Type", "method": SCHEDULE_JOB_METHOD})
		)
		job.frequency = "Cron"
		job.cron_format = _cron_for(settings)
		job.stopped = int(not (settings.enabled and settings.sync_enabled))
		if job.is_new():
			job.insert(ignore_permissions=True)
		else:
			job.save(ignore_permissions=True)
		for duplicate_name in job_names[1:]:
			frappe.db.set_value(
				"Scheduled Job Type", duplicate_name, "stopped", 1, update_modified=False
			)
	finally:
		try:
			lock.release()
		except Exception:
			frappe.logger("frappe_rahkaran").warning("Could not release the schedule update lock")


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
		self.monthly_day = max(1, min(cint(self.monthly_day or 1), 31))
		if self.login_method != "SessionLogin":
			frappe.throw(_("Only the verified SessionLogin method is currently available."))
		if self.employee_report_path:
			self.employee_report_path = validate_report_path(self.employee_report_path)
		if self.organization_report_path:
			self.organization_report_path = validate_report_path(self.organization_report_path)
		_validate_mapping(self.employee_field_mapping, _("Employee Field Mapping"))
		_validate_mapping(self.organization_field_mapping, _("Organization Field Mapping"))
		_validate_status_values(self.active_status_values, _("Active Status Values"))
		_validate_status_values(self.inactive_status_values, _("Inactive Status Values"))
		active = {
			item.strip().casefold()
			for item in _parse_json(self.active_status_values, _("Active Status Values"), list)
		}
		inactive = {
			item.strip().casefold()
			for item in _parse_json(self.inactive_status_values, _("Inactive Status Values"), list)
		}
		if active & inactive:
			frappe.throw(_("A status value cannot be both active and inactive."))
		if not DOMAIN_PATTERN.fullmatch(self.email_domain or "") or ".." in self.email_domain:
			frappe.throw(_("Email Domain is invalid."))
		if self.default_company and not frappe.db.exists("Company", self.default_company):
			frappe.throw(_("Company must link to an existing Company."))
		if self.schedule_type == "Custom Cron":
			from croniter import croniter

			if not croniter.is_valid((self.custom_cron or "").strip()):
				frappe.throw(_("Custom Cron must be a valid five-field cron expression."))
		if self.schedule_type == "Daily":
			try:
				time.fromisoformat(str(self.daily_time or "00:00:00"))
			except ValueError:
				frappe.throw(_("Daily Time must be a valid time."))
		if self.schedule_type == "Interval":
			maximum = {"Minutes": 59, "Hours": 23, "Days": 28}.get(self.interval_unit)
			if not maximum or not 1 <= cint(self.interval_value) <= maximum:
				frappe.throw(_("Interval value is outside the supported range."))
		if self.timezone:
			site_timezone = frappe.db.get_single_value("System Settings", "time_zone")
			if not site_timezone or self.timezone != site_timezone:
				frappe.throw(
					_(
						"Scheduled synchronization uses the site timezone; "
						"configure it in System Settings."
					)
				)
		if self.full_snapshot_verified:
			approved = cint(self.approved_snapshot_row_count)
			if not 1 <= approved <= self.max_rows:
				frappe.throw(_("Approved snapshot row count must be between 1 and Maximum Rows."))
		if self.send_welcome_email and not self.smtp_verified:
			frappe.throw(_("Verify outgoing email before enabling welcome messages."))
		# Validate the selected schedule before touching a Scheduled Job Type.
		from croniter import croniter

		if not croniter.is_valid(_cron_for(self)):
			frappe.throw(_("The configured synchronization schedule is invalid."))

	def on_update(self):
		previous = self.get_doc_before_save()
		if previous:
			for report_type in ("employee", "organization"):
				fields = (
					f"{report_type}_report_path",
					f"{report_type}_report_title",
					f"{report_type}_field_mapping",
				)
				if any(previous.get(fieldname) != self.get(fieldname) for fieldname in fields):
					status_field = f"{report_type}_report_status"
					validated_field = f"{report_type}_report_validated_at"
					if self.meta.has_field(status_field):
						self.db_set(
							{status_field: "Not Checked", validated_field: None},
						update_modified=False,
					)
						self.set(status_field, "Not Checked")
						self.set(validated_field, None)
		# Saved credentials invalidate all cached worker sessions.
		from frappe_rahkaran.auth.session_manager import invalidate

		invalidate()
		reconcile_schedule(self)
