import frappe
from frappe import _

EMPLOYEE_ISSUE_ROLE = "Rahkaran Employee"
EMPLOYEE_MOBILE_MANAGED_FIELD = "custom_rahkaran_mobile_managed"


def clear_manual_employee_mobile_marker(doc, method=None):
    """Stop importing manually edited Employee fields from Rahkaran."""
    if getattr(frappe.flags, "rahkaran_mobile_sync", False) or not doc.name:
        return
    fields = {
        "cell_number": EMPLOYEE_MOBILE_MANAGED_FIELD,
        "gender": "custom_rahkaran_gender_managed",
        "date_of_birth": "custom_rahkaran_birth_date_managed",
        "payroll_cost_center": "custom_rahkaran_managed_payroll_cost_center",
        "leave_approver": "custom_rahkaran_managed_leave_approver",
        "expense_approver": "custom_rahkaran_managed_expense_approver",
        "shift_request_approver": "custom_rahkaran_managed_shift_request_approver",
    }
    meta = frappe.get_meta("Employee")
    fields = {
        fieldname: marker
        for fieldname, marker in fields.items()
        if meta.has_field(fieldname) and meta.has_field(marker)
    }
    if not fields:
        return
    old = frappe.db.get_value("Employee", doc.name, list(fields), as_dict=True)
    if not old:
        return
    for fieldname, marker in fields.items():
        if (old.get(fieldname) or "") != (doc.get(fieldname) or "") and doc.get(marker):
            doc.set(marker, 0)


def clear_manual_department_organization_markers(doc, method=None):
    """Preserve manually edited department cost centers and approver rows."""
    if getattr(frappe.flags, "rahkaran_org_sync", False) or not doc.name:
        return
    meta = frappe.get_meta("Department")
    marker = "custom_rahkaran_managed_payroll_cost_center"
    if meta.has_field("payroll_cost_center") and meta.has_field(marker):
        old_cost_center = frappe.db.get_value("Department", doc.name, "payroll_cost_center")
        if (old_cost_center or "") != (doc.get("payroll_cost_center") or "") and doc.get(marker):
            doc.set(marker, 0)

    managed_row_field = "custom_rahkaran_managed"
    if not frappe.get_meta("Department Approver").has_field(managed_row_field):
        return
    for table in ("shift_request_approver", "leave_approvers", "expense_approvers"):
        if not meta.has_field(table):
            continue
        for row in doc.get(table) or []:
            if not row.get(managed_row_field) or not row.name:
                continue
            if not frappe.db.exists("Department Approver", row.name):
                continue
            old_approver = frappe.db.get_value("Department Approver", row.name, "approver")
            if old_approver != (row.approver or None):
                row.set(managed_row_field, 0)


def ensure_employee_issue_role():
    """Create a minimal Desk role with Issue baseline permissions for row-level hooks."""
    if not frappe.db.exists("Role", EMPLOYEE_ISSUE_ROLE):
        frappe.get_doc(
            {
                "doctype": "Role",
                "role_name": EMPLOYEE_ISSUE_ROLE,
                "desk_access": 1,
                "is_custom": 1,
            }
        ).insert(ignore_permissions=True)

    name = frappe.db.get_value(
        "Custom DocPerm",
        {"parent": "Issue", "role": EMPLOYEE_ISSUE_ROLE, "permlevel": 0, "if_owner": 0},
        "name",
    )
    if not name:
        from frappe.permissions import add_permission

        name = add_permission("Issue", EMPLOYEE_ISSUE_ROLE, 0, "read")
    permission = frappe.get_doc("Custom DocPerm", name)
    for field in ("read", "create", "write"):
        permission.set(field, 1)
    for field in (
        "delete",
        "submit",
        "cancel",
        "amend",
        "print",
        "email",
        "export",
        "share",
        "report",
        "select",
    ):
        if permission.meta.has_field(field):
            permission.set(field, 0)
    permission.save(ignore_permissions=True)

    # Once any Custom DocPerm exists for a DocType, Frappe evaluates the custom
    # permission set instead of the standard DocPerm rows. Preserve the expected
    # System Manager access explicitly in that custom set.
    manager_permission_name = frappe.db.get_value(
        "Custom DocPerm",
        {"parent": "Issue", "role": "System Manager", "permlevel": 0, "if_owner": 0},
        "name",
    )
    if not manager_permission_name:
        from frappe.permissions import add_permission

        manager_permission_name = add_permission("Issue", "System Manager", 0, "read")
    manager_permission = frappe.get_doc("Custom DocPerm", manager_permission_name)
    for field in (
        "read",
        "create",
        "write",
        "delete",
        "print",
        "email",
        "export",
        "share",
        "report",
        "select",
    ):
        if manager_permission.meta.has_field(field):
            manager_permission.set(field, 1)
    for field in ("submit", "cancel", "amend"):
        if manager_permission.meta.has_field(field):
            manager_permission.set(field, 0)
    manager_permission.save(ignore_permissions=True)
    communication_permission_name = frappe.db.get_value(
        "Custom DocPerm",
        {"parent": "Communication", "role": EMPLOYEE_ISSUE_ROLE, "permlevel": 0, "if_owner": 0},
        "name",
    )
    if not communication_permission_name:
        from frappe.permissions import add_permission

        communication_permission_name = add_permission(
            "Communication", EMPLOYEE_ISSUE_ROLE, 0, "read"
        )
    communication_permission = frappe.get_doc("Custom DocPerm", communication_permission_name)
    communication_permission.read = 1
    for field in (
        "create",
        "write",
        "delete",
        "submit",
        "cancel",
        "amend",
        "print",
        "email",
        "export",
        "share",
        "report",
        "select",
    ):
        if communication_permission.meta.has_field(field):
            communication_permission.set(field, 0)
    communication_permission.save(ignore_permissions=True)
    comment_permission_name = frappe.db.get_value(
        "Custom DocPerm",
        {"parent": "Comment", "role": EMPLOYEE_ISSUE_ROLE, "permlevel": 0, "if_owner": 0},
        "name",
    )
    if not comment_permission_name:
        from frappe.permissions import add_permission

        comment_permission_name = add_permission("Comment", EMPLOYEE_ISSUE_ROLE, 0, "read")
    comment_permission = frappe.get_doc("Custom DocPerm", comment_permission_name)
    comment_permission.read = 1
    for field in (
        "create",
        "write",
        "delete",
        "submit",
        "cancel",
        "amend",
        "print",
        "email",
        "export",
        "share",
        "report",
        "select",
    ):
        if comment_permission.meta.has_field(field):
            comment_permission.set(field, 0)
    comment_permission.save(ignore_permissions=True)
    support_permission_name = frappe.db.get_value(
        "Custom DocPerm",
        {"parent": "Communication", "role": "Support Team", "permlevel": 0, "if_owner": 0},
        "name",
    )
    if not support_permission_name:
        from frappe.permissions import add_permission

        support_permission_name = add_permission("Communication", "Support Team", 0, "read")
    support_permission = frappe.get_doc("Custom DocPerm", support_permission_name)
    support_permission.read = 1
    support_permission.create = 1
    support_permission.write = 1
    for field in (
        "delete",
        "submit",
        "cancel",
        "amend",
        "print",
        "email",
        "export",
        "share",
        "report",
        "select",
    ):
        if support_permission.meta.has_field(field):
            support_permission.set(field, 0)
    support_permission.save(ignore_permissions=True)
    comment_support_permission_name = frappe.db.get_value(
        "Custom DocPerm",
        {"parent": "Comment", "role": "Support Team", "permlevel": 0, "if_owner": 0},
        "name",
    )
    if not comment_support_permission_name:
        from frappe.permissions import add_permission

        comment_support_permission_name = add_permission("Comment", "Support Team", 0, "read")
    comment_support_permission = frappe.get_doc("Custom DocPerm", comment_support_permission_name)
    comment_support_permission.read = 1
    for field in (
        "create",
        "write",
        "delete",
        "submit",
        "cancel",
        "amend",
        "print",
        "email",
        "export",
        "share",
        "report",
        "select",
    ):
        if comment_support_permission.meta.has_field(field):
            comment_support_permission.set(field, 0)
    comment_support_permission.save(ignore_permissions=True)


def sync_existing_employee_issue_roles():
    """Grant the app role only to users linked from standard Employee records."""
    user_ids = set(frappe.get_all("Employee", filters={"user_id": ["!=", ""]}, pluck="user_id"))
    for user_id in user_ids:
        if (
            user_id
            and frappe.db.exists("User", user_id)
            and EMPLOYEE_ISSUE_ROLE not in frappe.get_roles(user_id)
        ):
            frappe.get_doc("User", user_id).add_roles(EMPLOYEE_ISSUE_ROLE)


def sync_employee_issue_role(doc, method=None):
    """Maintain the app role when Employee.user_id changes."""
    previous = doc.get_doc_before_save()
    old_user = previous.user_id if previous else None
    new_user = doc.user_id
    if new_user and frappe.db.exists("User", new_user):
        user_doc = frappe.get_doc("User", new_user)
        if EMPLOYEE_ISSUE_ROLE not in frappe.get_roles(new_user):
            user_doc.add_roles(EMPLOYEE_ISSUE_ROLE)
    if (
        old_user
        and old_user != new_user
        and not frappe.db.exists("Employee", {"user_id": old_user})
    ):
        _remove_role(old_user)


def remove_employee_issue_role(doc, method=None):
    user_id = doc.user_id
    if (
        user_id
        and len(frappe.get_all("Employee", filters={"user_id": user_id}, pluck="name", limit=2))
        == 1
    ):
        _remove_role(user_id)


def _remove_role(user_id):
    if not frappe.db.exists("User", user_id) or EMPLOYEE_ISSUE_ROLE not in frappe.get_roles(
        user_id
    ):
        return
    frappe.get_doc("User", user_id).remove_roles(EMPLOYEE_ISSUE_ROLE)


def get_descendant_employees(employee_names):
    """Return all transitive reports_to descendants; fail closed on a malformed cycle."""
    roots = set(employee_names)
    if not roots:
        return set(), False

    visited = set(roots)
    frontier = set(roots)
    descendants = set()
    while frontier:
        children = set(
            frappe.get_all(
                "Employee", filters={"reports_to": ["in", sorted(frontier)]}, pluck="name"
            )
        )
        if children & visited:
            return set(), True
        descendants.update(children)
        visited.update(children)
        frontier = children
    return descendants, False


def validate_reports_to_chain(doc, method=None):
    """Reject cycles before an Employee's manager link is saved."""
    manager = doc.reports_to
    visited = {doc.name} if doc.name else set()
    while manager:
        if manager in visited:
            frappe.throw(_("The Reports To hierarchy contains a cycle."))
        visited.add(manager)
        manager = frappe.db.get_value("Employee", manager, "reports_to")
