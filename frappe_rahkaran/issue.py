import frappe
from frappe import _


def set_issue_employee(doc, method=None):
    """Bind employee-created Issues to their own Employee record, ignoring forged values."""
    user = frappe.session.user
    roles = frappe.get_roles(user)
    if user in ("Guest", "Administrator") or {"System Manager", "Support Team"} & set(roles):
        return

    employees = frappe.get_all("Employee", filters={"user_id": user}, pluck="name", limit=2)
    if len(employees) == 1:
        doc.custom_rahkaran_employee = employees[0]
        doc.raised_by = frappe.db.get_value("User", user, "email") or user
    else:
        frappe.throw(_("Your account must be linked to exactly one Employee to create an Issue."))


def protect_issue_ownership(doc, method=None):
    """Keep employee edits from changing owner, status, routing, or exposing another ticket."""
    if doc.is_new() or frappe.session.user in ("Administrator",):
        return
    if "System Manager" in frappe.get_roles() or "Support Team" in frappe.get_roles():
        return
    previous = doc.get_doc_before_save()
    if not previous:
        return
    for fieldname in doc.meta.get_valid_columns():
        if fieldname in {"name", "description", "creation", "modified", "modified_by", "owner"}:
            continue
        if doc.get(fieldname) != previous.get(fieldname):
            doc.set(fieldname, previous.get(fieldname))
