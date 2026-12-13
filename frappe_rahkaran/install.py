import frappe

from frappe_rahkaran.organization import (
	ensure_employee_issue_role,
	sync_existing_employee_issue_roles,
)


def after_install():
	"""Create app-owned role permissions and the single settings record."""
	ensure_employee_issue_role()
	if not frappe.db.exists("Rahkaran Settings", "Rahkaran Settings"):
		frappe.get_doc({"doctype": "Rahkaran Settings"}).insert(ignore_permissions=True)
	sync_existing_employee_issue_roles()


def after_migrate():
	"""Keep app metadata and singleton settings initialized after migrations."""
	if frappe.db.exists("DocType", "Issue"):
		ensure_employee_issue_role()
		sync_existing_employee_issue_roles()
	if frappe.db.exists("DocType", "Rahkaran Settings") and not frappe.db.exists(
		"Rahkaran Settings", "Rahkaran Settings"
	):
		frappe.get_doc({"doctype": "Rahkaran Settings"}).insert(ignore_permissions=True)
