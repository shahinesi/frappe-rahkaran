import frappe

from frappe_rahkaran.organization import (
	ensure_employee_issue_role,
	sync_existing_employee_issue_roles,
)


def ensure_settings_singleton():
	"""Insert Singleton defaults once; frappe.db.exists always succeeds for Singles."""
	if not frappe.db.sql(
		"select 1 from `tabSingles` where doctype = %s limit 1", ("Rahkaran Settings",)
	):
		frappe.get_doc({"doctype": "Rahkaran Settings"}).insert(ignore_permissions=True)


def after_install():
	"""Create app-owned role permissions and the single settings record."""
	ensure_employee_issue_role()
	ensure_settings_singleton()
	sync_existing_employee_issue_roles()


def after_migrate():
	"""Keep app metadata and singleton settings initialized after migrations."""
	if frappe.db.exists("DocType", "Issue"):
		ensure_employee_issue_role()
		sync_existing_employee_issue_roles()
	if frappe.db.exists("DocType", "Rahkaran Settings"):
		ensure_settings_singleton()
