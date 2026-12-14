import frappe

from frappe_rahkaran.organization import get_descendant_employees


def _is_privileged(user):
    roles = frappe.get_roles(user)
    return user == "Administrator" or "System Manager" in roles or "Support Team" in roles


def _is_system_manager(user):
    return user == "Administrator" or "System Manager" in frappe.get_roles(user)


def _user_employees(user):
    return frappe.get_all("Employee", filters={"user_id": user}, pluck="name")


def _user_email(user):
    return frappe.db.get_value("User", user, "email") or user


def _accessible_employee_names(user):
    own = set(_user_employees(user))
    children, cycle = get_descendant_employees(own)
    return own | (set() if cycle else children)


def get_issue_permission_query_conditions(user=None):
    """Scope Issue lists, reports and REST list endpoints to self and real descendants."""
    user = user or frappe.session.user
    if _is_privileged(user):
        return None

    employee_names = _accessible_employee_names(user)
    if not employee_names:
        return "1=0"
    users = {user}
    if employee_names:
        users.update(
            frappe.get_all(
                "Employee", filters={"name": ["in", sorted(employee_names)]}, pluck="user_id"
            )
        )
    emails = sorted({_user_email(account) for account in users if account})
    clauses = []
    if employee_names:
        values = ", ".join(frappe.db.escape(name) for name in sorted(employee_names))
        clauses.append(f"tabIssue.custom_rahkaran_employee in ({values})")
    if emails:
        values = ", ".join(frappe.db.escape(email) for email in emails)
        clauses.append(
            "(coalesce(tabIssue.custom_rahkaran_employee, '') = '' "
            f"and tabIssue.raised_by in ({values}))"
        )
    if not clauses:
        return "1=0"
    return "(" + " or ".join(clauses) + ")"


def get_communication_permission_query_conditions(user=None):
    """Expose only timeline entries directly attached to readable Issues."""
    user = user or frappe.session.user
    if _is_system_manager(user):
        return None
    if "Support Team" in frappe.get_roles(user):
        return (
            "tabCommunication.reference_doctype = 'Issue' "
            "and exists (select 1 from tabIssue "
            "where tabIssue.name = tabCommunication.reference_name)"
        )
    issue_condition = get_issue_permission_query_conditions(user)
    if not issue_condition or issue_condition == "1=0":
        return "1=0"
    return (
        "tabCommunication.reference_doctype = 'Issue' "
        "and tabCommunication.reference_name in "
        f"(select name from tabIssue where {issue_condition})"
    )


def get_comment_permission_query_conditions(user=None):
    """Limit Employee and Support Team comment lists to readable Issue timelines."""
    user = user or frappe.session.user
    roles = set(frappe.get_roles(user))
    if _is_system_manager(user) or not ({"Rahkaran Employee", "Support Team"} & roles):
        return None

    if "Support Team" in roles:
        issue_condition = (
            "tabIssue.name = tabComment.reference_name and tabComment.reference_doctype = 'Issue'"
        )
    else:
        issue_condition = (
            "tabIssue.name = tabComment.reference_name "
            "and tabComment.reference_doctype = 'Issue' "
            f"and ({get_issue_permission_query_conditions(user) or '1=0'})"
        )

    # Do not expose comments on other doctypes through the generic Comment list: Frappe's
    # standard query filter checks readable doctypes, not every linked document's permission.
    return f"exists (select 1 from tabIssue where {issue_condition})"


def has_issue_permission(doc, ptype="read", user=None):
    """Apply server-side access to Issue document reads and writes."""
    user = user or frappe.session.user
    if _is_privileged(user):
        return True

    if ptype == "create":
        return len(_user_employees(user)) == 1
    if ptype not in ("read", "write"):
        return False
    if not doc:
        return False

    employee_names = _accessible_employee_names(user)
    linked_employee = getattr(doc, "custom_rahkaran_employee", None)
    if linked_employee:
        is_own = linked_employee in employee_names
    else:
        accounts = {user}
        if employee_names:
            accounts.update(
                frappe.get_all(
                    "Employee", filters={"name": ["in", sorted(employee_names)]}, pluck="user_id"
                )
            )
        is_own = getattr(doc, "raised_by", None) in {
            _user_email(account) for account in accounts if account
        }
    if not is_own:
        return False
    # Managers can inspect their reporting tree; only the ticket owner may edit it.
    if ptype == "write" and getattr(doc, "custom_rahkaran_employee", None) not in set(
        _user_employees(user)
    ):
        return False
    return True


def has_communication_permission(doc, ptype="read", user=None, debug=False):
    """Scope Communication reads and support replies to Issue documents."""
    user = user or frappe.session.user
    if _is_system_manager(user):
        return True
    if not doc or doc.reference_doctype != "Issue" or not doc.reference_name:
        return False
    if ptype == "read":
        return frappe.has_permission(
            "Issue", "read", doc=doc.reference_name, user=user, debug=debug
        )
    if ptype in ("create", "write") and "Support Team" in frappe.get_roles(user):
        return frappe.has_permission(
            "Issue", "write", doc=doc.reference_name, user=user, debug=debug
        )
    return False


def has_comment_permission(doc, ptype="read", user=None, debug=False):
    """Enforce parent Issue scope on direct Comment documents and REST access."""
    user = user or frappe.session.user
    if _is_system_manager(user):
        return True
    if not doc:
        return False

    reference_doctype = getattr(doc, "reference_doctype", None)
    reference_name = getattr(doc, "reference_name", None)
    if reference_doctype == "Issue":
        if not reference_name:
            return False
        if ptype == "read":
            return frappe.has_permission(
                "Issue", "read", doc=reference_name, user=user, debug=debug
            )
        if ptype in ("create", "write") and "Support Team" in frappe.get_roles(user):
            return frappe.has_permission(
                "Issue", "write", doc=reference_name, user=user, debug=debug
            )
        return False

    # Preserve Frappe's built-in parent checks for comments on every other DocType.
    from frappe.core.doctype.comment.comment import has_permission

    return has_permission(doc, ptype=ptype, user=user, debug=debug)
