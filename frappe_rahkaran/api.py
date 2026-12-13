import frappe
from frappe import _
from frappe.utils import cint

from frappe_rahkaran.sync.connector import test_connection as _test_connection
from frappe_rahkaran.sync.service import run_sync


def _require_manager():
	frappe.only_for("System Manager")


@frappe.whitelist()
def test_connection():
	_require_manager()
	settings = frappe.get_single("Rahkaran Settings")
	column_count = _test_connection(settings)
	return {"ok": True, "mapped_columns": column_count}


@frappe.whitelist()
def sync(dry_run=0):
	_require_manager()
	return run_sync(dry_run=cint(dry_run))


@frappe.whitelist()
def retry_failed_sync(log_name, dry_run=0):
	_require_manager()
	log = frappe.get_doc("Rahkaran Sync Log", log_name)
	if log.status != "Failed":
		frappe.throw(_("Only a failed synchronization can be retried."))
	return run_sync(dry_run=cint(dry_run), retry_of=log.name)
