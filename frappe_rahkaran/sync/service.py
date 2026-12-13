import frappe
from frappe import _
from frappe.utils import now_datetime

from frappe_rahkaran.sync.connector import fetch_employee_rows, get_value_mapping

EMPLOYEE_LINK_FIELDS = {"company": "Company", "department": "Department", "designation": "Designation", "gender": "Gender"}
EMPLOYEE_DATA_FIELDS = {
	"first_name",
	"last_name",
	"employee_number",
	"date_of_birth",
	"date_of_joining",
	"status",
}


def _existing_employee(external_id, email):
	matches = frappe.get_all(
		"Employee", filters={"custom_rahkaran_employee_id": external_id}, pluck="name", limit=2
	)
	if len(matches) > 1:
		frappe.throw(_("More than one Employee uses the same Rahkaran ID."))
	name = matches[0] if matches else None
	if not name and email:
		matches = frappe.get_all("Employee", filters={"user_id": email}, pluck="name", limit=2)
		if len(matches) == 1:
			name = matches[0]
	return name


def _mapped_values(row, mapping, value_mapping, default_company):
	values = {target: row.get(source) for target, source in mapping.items()}
	for target, mapping_values in value_mapping.items():
		if values.get(target) not in (None, ""):
			values[target] = mapping_values.get(str(values[target]), values[target])
	values["employee_id"] = str(values.get("employee_id") or "").strip()
	values["employee_name"] = str(values.get("employee_name") or "").strip()
	values["email"] = str(values.get("email") or "").strip().lower()
	values["company"] = values.get("company") or default_company
	return values


def _employee_values(values, external_id):
	first_name = values.get("first_name") or values.get("employee_name")
	data = {
		"custom_rahkaran_employee_id": external_id,
		"first_name": first_name,
		"last_name": values.get("last_name"),
		"company": values.get("company"),
	}
	for field in EMPLOYEE_DATA_FIELDS:
		if field in values and values[field] not in (None, ""):
			data[field] = values[field]
	for field, doctype in EMPLOYEE_LINK_FIELDS.items():
		value = values.get(field)
		if not value:
			continue
		if frappe.db.exists(doctype, value):
			data[field] = value
		else:
			frappe.throw(_("Mapped {0} does not match an existing {1}.").format(field, doctype))
	if values.get("email"):
		user = frappe.db.get_value("User", {"email": values["email"], "enabled": 1}, "name")
		if user:
			data["user_id"] = user
	return data


def _missing_required(data):
	return [field for field in ("first_name", "company", "gender", "date_of_birth", "date_of_joining") if not data.get(field)]


def _validate_manager_graph(rows, mapping):
	manager_by_employee = {}
	for row in rows:
		external_id = str(row.get(mapping["employee_id"]) or "").strip()
		manager_id = row.get(mapping["manager_id"]) if mapping.get("manager_id") else None
		if external_id:
			manager_id = str(manager_id).strip() if manager_id else ""
			if external_id in manager_by_employee and manager_by_employee[external_id] != manager_id:
				frappe.throw(_("The source contains conflicting records for one Employee ID."))
			manager_by_employee[external_id] = manager_id
	for employee_id in manager_by_employee:
		visited = set()
		current = employee_id
		while current and current in manager_by_employee:
			if current in visited:
				frappe.throw(_("The source organization contains a reporting cycle; synchronization was stopped."))
			visited.add(current)
			current = manager_by_employee[current]


def _sync_rows(settings, mapping, rows, dry_run):
	created = updated = skipped = 0
	warnings = set()
	manager_links = {}
	seen_ids = set()
	value_mapping = get_value_mapping(settings)
	_validate_manager_graph(rows, mapping)
	source_ids = {str(row.get(mapping["employee_id"]) or "").strip() for row in rows}
	for row in rows:
		values = _mapped_values(row, mapping, value_mapping, settings.default_company)
		external_id = values["employee_id"]
		if not external_id or not values["employee_name"]:
			skipped += 1
			warnings.add(_("Required source ID or employee name is missing"))
			continue
		if external_id in seen_ids:
			skipped += 1
			warnings.add(_("Duplicate source Employee ID was skipped"))
			continue
		seen_ids.add(external_id)
		manager_id = str(values.get("manager_id") or "").strip()
		if manager_id and manager_id not in source_ids and not frappe.db.exists(
			"Employee", {"custom_rahkaran_employee_id": manager_id}
		):
			skipped += 1
			warnings.add(_("A manager ID does not match this view or an Employee already synchronized"))
			continue
		user_id = None
		if values["email"]:
			user_id = frappe.db.get_value("User", {"email": values["email"], "enabled": 1}, "name")
		try:
			data = _employee_values(values, external_id)
		except Exception:
			skipped += 1
			warnings.add(_("A mapped ERPNext Link does not match an existing record"))
			continue
		if user_id:
			data["user_id"] = user_id
		name = _existing_employee(external_id, user_id or values["email"])
		if not name and not settings.create_missing_employees:
			skipped += 1
			warnings.add(_("Creation of missing Employees is disabled"))
			continue
		if not name and (missing := _missing_required(data)):
			skipped += 1
			warnings.add(_("Missing Employee values: {0}").format(", ".join(_(field) for field in missing)))
			continue
		manager_links[external_id] = values.get("manager_id")
		if dry_run:
			if name:
				updated += 1
			else:
				created += 1
			continue

		savepoint = "rahkaran_row"
		frappe.db.savepoint(savepoint)
		try:
			if name:
				doc = frappe.get_doc("Employee", name)
				for field, value in data.items():
					if value is not None:
						setattr(doc, field, value)
				doc.save(ignore_permissions=True)
				updated += 1
			else:
				doc = frappe.get_doc({"doctype": "Employee", **data, "status": data.get("status") or "Active"})
				doc.insert(ignore_permissions=True)
				updated_name = doc.name
				created += 1
				name = updated_name
			if values.get("manager_id"):
				manager_links[external_id] = (values["manager_id"], name)
		except Exception:
			frappe.db.rollback(save_point=savepoint)
			skipped += 1
			warnings.add(_("An Employee failed ERPNext validation and was skipped"))

	if not dry_run:
		for link in manager_links.values():
			if not isinstance(link, tuple):
				continue
			manager_id, employee_name = link
			manager_name = frappe.db.get_value(
				"Employee", {"custom_rahkaran_employee_id": str(manager_id)}, "name"
			)
			if not manager_name:
				skipped += 1
				warnings.add(_("A manager could not be resolved after employee synchronization"))
				continue
			if manager_name != employee_name:
				savepoint = "rahkaran_manager"
				frappe.db.savepoint(savepoint)
				try:
					doc = frappe.get_doc("Employee", employee_name)
					doc.reports_to = manager_name
					doc.save(ignore_permissions=True)
				except Exception:
					frappe.db.rollback(save_point=savepoint)
					skipped += 1
					warnings.add(_("A reports_to link failed Employee validation"))
	return {"created": created, "updated": updated, "skipped": skipped, "warnings": sorted(warnings)}


def _error_message(exc):
	message = str(exc)
	try:
		secret = frappe_rahkaran_password()
		if secret:
			message = message.replace(secret, "[redacted]")
	except Exception:
		pass
	return message[:1000]


def frappe_rahkaran_password():
	from frappe_rahkaran.sync.connector import get_connection_config

	return get_connection_config().get("password")


def _save_log(log, **values):
	for key, value in values.items():
		setattr(log, key, value)
	log.save(ignore_permissions=True)


def run_sync(dry_run=False, retry_of=None):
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
		mapping, rows = fetch_employee_rows(settings)
		counts = _sync_rows(settings, mapping, rows, bool(dry_run))
		ended = now_datetime()
		_save_log(
			log,
			status="Success",
			ended_at=ended,
			records_read=len(rows),
			records_created=counts["created"],
			records_updated=counts["updated"],
			records_skipped=counts["skipped"],
			warning_message="\n".join(counts["warnings"]),
		)
		if not dry_run:
			settings.last_sync_at = ended
		settings.last_sync_status = "Dry Run" if dry_run else "Success"
		settings.last_sync_message = _("Read {0}; created {1}; updated {2}; skipped {3}.").format(
			len(rows), counts["created"], counts["updated"], counts["skipped"]
		)
		settings.last_sync_error = ""
		settings.save(ignore_permissions=True)
		return {"ok": True, "dry_run": bool(dry_run), "log": log.name, "records_read": len(rows), **counts}
	except Exception as exc:
		message = _error_message(exc)
		if log:
			_save_log(log, status="Failed", ended_at=now_datetime(), error_message=message)
		settings.last_sync_status = "Failed"
		settings.last_sync_error = message
		settings.save(ignore_permissions=True)
		return {"ok": False, "dry_run": bool(dry_run), "log": log.name if log else None, "error": message}
	finally:
		try:
			lock.release()
		except Exception:
			frappe.logger("frappe_rahkaran").warning("Could not release the expired sync lock")


def sync_if_due():
	settings = frappe.get_single("Rahkaran Settings")
	if not settings.enabled:
		return
	if not settings.last_sync_at or (now_datetime() - settings.last_sync_at).total_seconds() >= int(
		settings.sync_interval_minutes or 60
	) * 60:
		return run_sync(dry_run=False)
