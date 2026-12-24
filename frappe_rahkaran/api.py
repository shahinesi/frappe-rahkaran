import json
from html.parser import HTMLParser

import frappe
from frappe import _
from frappe.utils import cint, now_datetime
from frappe.utils.background_jobs import enqueue, get_job

from frappe_rahkaran.auth.session_manager import get_session, invalidate
from frappe_rahkaran.client.exceptions import AuthenticationError, ConnectionError, RahkaranError
from frappe_rahkaran.rahkaran.doctype.rahkaran_settings.rahkaran_settings import (
	reconcile_schedule,
)
from frappe_rahkaran.reporting.report_client import inspect_report
from frappe_rahkaran.sync.service import SYNC_LOCK_KEY, run_sync

ORGANIZATION_NODE_DOCTYPE = "Rahkaran Organization Node"
SYNC_JOB_ID = "frappe_rahkaran_sync"
SYNC_JOB_TIMEOUT = 3600
SYNC_LOCK_RELEASE_SCRIPT = (
	"if redis.call('get', KEYS[1]) == ARGV[1] then "
	"return redis.call('del', KEYS[1]) else return 0 end"
)


class _PlainTextErrorParser(HTMLParser):
	"""Drop markup from server error messages without rendering or fetching it."""

	_BLOCK_TAGS = {"br", "div", "li", "p"}

	def __init__(self):
		super().__init__(convert_charrefs=True)
		self.parts = []
		self._ignored_depth = 0

	def handle_starttag(self, tag, attrs):
		if tag in {"script", "style", "iframe", "object"}:
			self._ignored_depth += 1
		elif not self._ignored_depth and tag in self._BLOCK_TAGS:
			self.parts.append("\n")

	def handle_endtag(self, tag):
		if tag in {"script", "style", "iframe", "object"} and self._ignored_depth:
			self._ignored_depth -= 1
		elif not self._ignored_depth and tag in self._BLOCK_TAGS:
			self.parts.append("\n")

	def handle_data(self, data):
		if not self._ignored_depth:
			self.parts.append(data)


def _plain_error_text(message):
	parser = _PlainTextErrorParser()
	parser.feed(str(message))
	return " ".join(" ".join(parser.parts).split())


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
	return _plain_error_text(message)[:500]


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
		title_field = f"{report_type}_report_title"
		status_field = f"{report_type}_report_status"
		validated_field = f"{report_type}_report_validated_at"
		contracts = {
			"employee": {
				"id", "employeeCode", "partyId", "fullName", "nationalId", "mobile",
				"state", "stateTitle", "inactiveDate", "inactiveDatePersian", "gender",
				"genderTitle", "birthDatePersian", "statuteId", "statuteNumber",
				"statuteStatus", "statuteStatusTitle", "applyDate", "expiryDate", "confirmDate",
				"employmentTypeId", "employmentTypeTitle", "departmentId", "departmentTitle",
				"jobId", "jobTitle", "postId", "postTitle",
			},
			"organization": {
				"NodeKey", "ParentKey", "NodeType", "NodeTitle", "DepartmentCode",
				"DepartmentTitle", "PostCode", "PostTitle", "EmployeeCode", "EmployeeName",
				"PostGrade", "JobTitle", "JobClassTitle", "JobRank", "JobGroupTitle",
				"JobGroupCode", "Mobile", "EmploymentDate", "CostCenterTitle",
			},
		}[report_type]
		core_headers = {
			"employee": {"id", "employeeCode", "fullName", "nationalId", "stateTitle"},
			"organization": {"NodeKey", "ParentKey", "NodeType", "EmployeeCode", "EmploymentDate"},
		}[report_type]
		candidates = [
			section
			for section in sections
			if core_headers <= {column["name"] for column in section["columns"]}
		]
		configured_title = (settings.get(title_field) or "").strip()
		matching = [section for section in candidates if section["title"] == configured_title]
		selected = candidates[0] if len(candidates) == 1 else (
			matching[0] if len(matching) == 1 else None
		)
		if selected:
			available = {column["name"] for column in selected["columns"]}
			missing_columns = sorted(contracts - available)
			mapping_field = f"{report_type}_field_mapping"
			required_targets = {
				"employee": {"employee_id", "full_name"},
				"organization": {"employee_number", "date_of_joining"},
			}[report_type]
			try:
				mapping = json.loads(settings.get(mapping_field) or "{}")
				mapping_valid = (
					isinstance(mapping, dict)
					and required_targets <= set(mapping)
					and set(mapping.values()) <= available
				)
			except (TypeError, ValueError):
				mapping_valid = False
			validation_status = (
				"Incomplete" if not mapping_valid else "Changed" if missing_columns else "Verified"
			)
			settings.db_set(
				{
					title_field: selected["title"],
					status_field: validation_status,
					validated_field: now_datetime(),
				},
				update_modified=False,
			)
			settings.set(title_field, selected["title"])
			settings.set(status_field, validation_status)
		elif len(candidates) > 1:
			settings.db_set(status_field, "Incomplete", update_modified=False)
		elif sections and not candidates:
			settings.db_set(status_field, "Changed", update_modified=False)
		else:
			settings.db_set(status_field, "Incomplete", update_modified=False)
		return {
			"ok": True,
			"report_type": report_type,
			"sections": sections,
			"missing_columns": missing_columns if selected else [],
		}
	except Exception as exc:
		message = _safe_error(exc, settings)
		settings.db_set(
			{"last_error": message, f"{report_type}_report_status": "Failed"}, update_modified=False
		)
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
	dry_run = bool(cint(dry_run))
	previous_job = get_job(SYNC_JOB_ID)
	if previous_job:
		_previous_status = previous_job.get_status(refresh=True)
		_previous_status = getattr(_previous_status, "value", _previous_status)
		if _previous_status in {"queued", "started"}:
			queue_args = getattr(previous_job, "kwargs", {}) or {}
			job_kwargs = queue_args.get("kwargs", {}) if isinstance(queue_args, dict) else {}
			active_dry_run = (
				bool(job_kwargs.get("dry_run")) if isinstance(job_kwargs, dict) else False
			)
			return {
				"ok": True,
				"status": "Started" if _previous_status == "started" else "Queued",
				"job_id": SYNC_JOB_ID,
				"dry_run": active_dry_run,
			}
		if _previous_status in {"failed", "finished", "stopped", "canceled"}:
			_release_abandoned_sync_lock(previous_job)
	lock_token = frappe.generate_hash(length=32)
	enqueue(
		_run_sync_background,
		queue="long",
		timeout=SYNC_JOB_TIMEOUT,
		job_id=SYNC_JOB_ID,
		deduplicate=True,
		enqueue_after_commit=True,
		dry_run=dry_run,
		lock_token=lock_token,
	)
	return {"ok": True, "status": "Queued", "job_id": SYNC_JOB_ID, "dry_run": dry_run}


def _run_sync_background(dry_run=False, retry_of=None, lock_token=None):
	return run_sync(dry_run=bool(dry_run), retry_of=retry_of, lock_token=lock_token)


def _release_abandoned_sync_lock(job):
	"""Release only the failed sync job's own lock after that job is terminal."""
	queue_args = getattr(job, "kwargs", {}) or {}
	job_kwargs = queue_args.get("kwargs", {}) if isinstance(queue_args, dict) else {}
	lock_token = job_kwargs.get("lock_token") if isinstance(job_kwargs, dict) else None
	if not lock_token:
		return False
	if frappe.get_all("Rahkaran Sync Log", filters={"status": "Running"}, pluck="name", limit=1):
		return False
	return bool(
		frappe.cache().eval(SYNC_LOCK_RELEASE_SCRIPT, 1, SYNC_LOCK_KEY, lock_token)
	)


@frappe.whitelist(methods=["GET", "POST"])
def get_sync_job_status(job_id):
	_require_manager()
	if job_id != SYNC_JOB_ID:
		frappe.throw(_("Invalid Rahkaran synchronization job."))

	job = get_job(job_id)
	if not job:
		return {"status": "Missing"}

	status = job.get_status(refresh=True)
	status = getattr(status, "value", status)
	if status == "finished":
		_release_abandoned_sync_lock(job)
		return {"status": "Finished", "result": job.return_value(refresh=True)}
	if status in {"failed", "stopped", "canceled"}:
		_release_abandoned_sync_lock(job)
		return {
			"status": "Failed",
			"error": _(
				"The background synchronization stopped unexpectedly. "
				"Check the Sync Log and try again."
			),
		}
	return {"status": "Started" if status == "started" else "Queued"}


@frappe.whitelist(methods=["POST"])
def retry_failed_sync(log_name, dry_run=0):
	_require_manager()
	log = frappe.get_doc("Rahkaran Sync Log", log_name)
	if log.status != "Failed":
		frappe.throw(_("Only a failed synchronization can be retried."))
	dry_run = bool(cint(dry_run))
	previous_job = get_job(SYNC_JOB_ID)
	if previous_job:
		_previous_status = previous_job.get_status(refresh=True)
		_previous_status = getattr(_previous_status, "value", _previous_status)
		if _previous_status in {"failed", "finished", "stopped", "canceled"}:
			_release_abandoned_sync_lock(previous_job)
	lock_token = frappe.generate_hash(length=32)
	enqueue(
		_run_sync_background,
		queue="long",
		timeout=SYNC_JOB_TIMEOUT,
		job_id=SYNC_JOB_ID,
		deduplicate=True,
		enqueue_after_commit=True,
		dry_run=dry_run,
		retry_of=log.name,
		lock_token=lock_token,
	)
	return {"ok": True, "status": "Queued", "job_id": SYNC_JOB_ID, "dry_run": dry_run}


@frappe.whitelist()
def get_organization_tree_nodes(doctype, parent="", **kwargs):
	"""Serve the standard Frappe Tree View in Rahkaran source order."""
	if doctype != ORGANIZATION_NODE_DOCTYPE:
		frappe.throw(_("This endpoint only serves the Rahkaran organization tree."))
	if not frappe.has_permission(ORGANIZATION_NODE_DOCTYPE, ptype="read"):
		frappe.throw(
			_("You do not have permission to read the Rahkaran organization tree."),
			frappe.PermissionError,
		)
	if not frappe.db.has_column(ORGANIZATION_NODE_DOCTYPE, "source_order"):
		frappe.throw(_("Run the app migration before opening the Rahkaran organization tree."))

	filters = {}
	if frappe.db.has_column(ORGANIZATION_NODE_DOCTYPE, "source_present"):
		filters["source_present"] = 1
	filters["parent_node"] = parent if parent else ["is", "not set"]
	return frappe.get_all(
		ORGANIZATION_NODE_DOCTYPE,
		filters=filters,
		fields=["name as value", "node_title as title", "is_group as expandable"],
		order_by="source_order asc, lft asc, name asc",
		limit_page_length=0,
	)


@frappe.whitelist()
def get_organizational_chart_children(company, parent=None):
	"""Keep HRMS chart access rules and cards, ordering teams by source hierarchy."""
	from hrms.hr.page.organizational_chart.organizational_chart import (
		get_children as get_hrms_chart_children,
	)

	children = get_hrms_chart_children(company, parent)
	return _sort_hrms_chart_nodes(children)


@frappe.whitelist()
def get_all_organizational_chart_nodes(company):
	"""Keep HRMS expand-all behavior and order every loaded employee by source hierarchy."""
	from hrms.hr.page.organizational_chart.organizational_chart import (
		get_all_nodes as get_hrms_chart_nodes,
	)

	nodes = get_hrms_chart_nodes(company)
	return _sort_hrms_chart_nodes(nodes)


def _sort_hrms_chart_nodes(nodes):
	"""Stable-sort HRMS chart cards by linked Rahkaran occupant order."""
	if not nodes or not frappe.db.has_column(ORGANIZATION_NODE_DOCTYPE, "source_order"):
		return nodes

	employee_names = [node.get("id") for node in nodes if node.get("id")]
	if not employee_names:
		return nodes

	organization_nodes = frappe.get_all(
		ORGANIZATION_NODE_DOCTYPE,
		filters={
			"employee": ["in", employee_names],
			**(
				{"source_present": 1}
				if frappe.db.has_column(ORGANIZATION_NODE_DOCTYPE, "source_present")
				else {}
			),
		},
		fields=["employee", "source_order", "lft"],
		order_by="source_order asc, lft asc, name asc",
		limit_page_length=0,
	)
	source_order_by_employee = {}
	for node in organization_nodes:
		employee = node.get("employee")
		source_order = node.get("source_order")
		order = source_order if source_order is not None else node.get("lft")
		if employee and order is not None:
			source_order_by_employee.setdefault(employee, order)

	return _sort_chart_nodes_by_source_order(nodes, source_order_by_employee)


def _sort_chart_nodes_by_source_order(nodes, source_order_by_employee):
	"""Stable-sort chart cards by their linked occupant node; retain unmatched card order."""
	original_position = {node.get("id"): index for index, node in enumerate(nodes)}
	return sorted(
		nodes,
		key=lambda node: (
			node.get("id") not in source_order_by_employee,
			source_order_by_employee.get(node.get("id"), 0),
			original_position.get(node.get("id"), 0),
		),
	)
