from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.client import get as client_get
from frappe.client import get_list as client_get_list
from frappe.desk.form.load import get_comments
from frappe.desk.form.utils import add_comment
from frappe.tests.utils import FrappeTestCase

from frappe_rahkaran.organization import validate_reports_to_chain


class TestIssuePermissions(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = frappe.get_all("Company", pluck="name", limit=1)[0]
        cls.gender = (
            "Male"
            if frappe.db.exists("Gender", "Male")
            else frappe.get_all("Gender", pluck="name", limit=1)[0]
        )

    def setUp(self):
        super().setUp()
        self.token = uuid4().hex[:10]
        self.users = []
        self.employees = []
        self.issues = []

    def _user(self, suffix, roles=None):
        email = f"rahkaran-{suffix}-{self.token}@example.test"
        user = frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": suffix.title(),
                "enabled": 1,
                "user_type": "System User",
                "send_welcome_email": 0,
            }
        )
        user.flags.no_welcome_mail = True
        user.insert(ignore_permissions=True)
        for role in roles or []:
            user.add_roles(role)
        self.users.append(email)
        return email

    def _employee(self, suffix, user_id=None, reports_to=None):
        doc = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": f"{suffix}-{self.token}",
                "company": self.company,
                "gender": self.gender,
                "date_of_birth": "1990-01-01",
                "date_of_joining": "2020-01-01",
                "user_id": user_id,
                "reports_to": reports_to,
                "status": "Active",
            }
        ).insert(ignore_permissions=True)
        self.employees.append(doc.name)
        return doc

    def _issue(self, user_id, forged_employee=None):
        previous = frappe.session.user
        frappe.set_user(user_id)
        try:
            doc = frappe.get_doc(
                {
                    "doctype": "Issue",
                    "subject": f"Access test {self.token}",
                    "description": "Permission regression fixture",
                    "custom_rahkaran_employee": forged_employee,
                }
            ).insert()
            self.issues.append(doc.name)
            return doc
        finally:
            frappe.set_user(previous)

    def _communication(self, issue=None):
        data = {
            "doctype": "Communication",
            "subject": f"Access test communication {self.token}",
            "communication_type": "Communication",
            "communication_medium": "Chat",
            "status": "Linked",
            "sent_or_received": "Sent",
        }
        if issue:
            data.update(reference_doctype="Issue", reference_name=issue.name)
        return frappe.get_doc(data).insert(ignore_permissions=True)

    def test_employee_sees_only_own_issue_and_forged_owner_is_ignored(self):
        owner = self._user("owner")
        other = self._user("other")
        owner_employee = self._employee("owner", owner)
        other_employee = self._employee("other", other)
        own_issue = self._issue(owner, forged_employee=other_employee.name)
        other_issue = self._issue(other)
        own_communication = self._communication(own_issue)
        other_communication = self._communication(other_issue)
        previous = frappe.session.user
        frappe.set_user(owner)
        try:
            own_comment = add_comment("Issue", own_issue.name, "Owner follow-up", owner, "Owner")
        finally:
            frappe.set_user(previous)
        frappe.set_user(other)
        try:
            other_comment = add_comment(
                "Issue", other_issue.name, "Other follow-up", other, "Other"
            )
        finally:
            frappe.set_user(previous)

        self.assertEqual(own_issue.custom_rahkaran_employee, owner_employee.name)
        self.assertTrue(frappe.has_permission("Issue", "create", user=owner))
        self.assertTrue(frappe.has_permission("Issue", "read", doc=own_issue, user=owner))
        self.assertTrue(frappe.has_permission("Issue", "write", doc=own_issue, user=owner))
        self.assertFalse(frappe.has_permission("Issue", "read", doc=other_issue, user=owner))
        self.assertIn("Rahkaran Employee", frappe.get_roles(owner))
        self.assertNotIn("Support Team", frappe.get_roles(owner))
        previous = frappe.session.user
        frappe.set_user(owner)
        try:
            with self.assertRaises(frappe.PermissionError):
                add_comment("Issue", other_issue.name, "Must not be exposed", owner, "Owner")
            self.assertEqual(client_get("Issue", own_issue.name)["name"], own_issue.name)
            with self.assertRaises(frappe.PermissionError):
                client_get("Issue", other_issue.name)
            own_issue_names = {row["name"] for row in client_get_list("Issue", fields=["name"])}
            self.assertIn(own_issue.name, own_issue_names)
            self.assertNotIn(other_issue.name, own_issue_names)
            self.assertEqual(
                client_get("Communication", own_communication.name)["name"], own_communication.name
            )
            with self.assertRaises(frappe.PermissionError):
                client_get("Communication", other_communication.name)
            self.assertEqual(client_get("Comment", own_comment.name)["name"], own_comment.name)
            with self.assertRaises(frappe.PermissionError):
                client_get("Comment", other_comment.name)
            comment_rows = {
                row["name"]
                for row in client_get_list(
                    "Comment", filters={"reference_doctype": "Issue"}, fields=["name"]
                )
            }
            self.assertIn(own_comment.name, comment_rows)
            self.assertNotIn(other_comment.name, comment_rows)
            own_comments = {comment.name for comment in get_comments("Issue", own_issue.name)}
            other_comments = {comment.name for comment in get_comments("Issue", other_issue.name)}
            self.assertIn(own_comment.name, own_comments)
            self.assertNotIn(other_comment.name, own_comments)
            self.assertNotIn(other_comment.name, other_comments)
            communications = set(frappe.get_list("Communication", pluck="name"))
            self.assertIn(own_communication.name, communications)
            self.assertNotIn(other_communication.name, communications)
        finally:
            frappe.set_user(previous)

        previous = frappe.session.user
        frappe.set_user(owner)
        try:
            own_issue.custom_rahkaran_employee = other_employee.name
            own_issue.status = "Closed"
            own_issue.description = "Follow-up from the owner"
            own_issue.save(ignore_permissions=True)
        finally:
            frappe.set_user(previous)
        refreshed = frappe.get_doc("Issue", own_issue.name)
        self.assertEqual(refreshed.custom_rahkaran_employee, owner_employee.name)
        self.assertNotEqual(refreshed.status, "Closed")
        self.assertEqual(refreshed.description, "Follow-up from the owner")

    def test_manager_sees_direct_and_indirect_reports_but_not_other_unit(self):
        manager = self._user("manager")
        direct_user = self._user("direct")
        indirect_user = self._user("indirect")
        outsider = self._user("outsider")
        manager_employee = self._employee("manager", manager)
        direct_employee = self._employee("direct", direct_user, manager_employee.name)
        self._employee("indirect", indirect_user, direct_employee.name)
        self._employee("outsider", outsider)
        direct_issue = self._issue(direct_user)
        indirect_issue = self._issue(indirect_user)
        outsider_issue = self._issue(outsider)

        self.assertTrue(frappe.has_permission("Issue", "read", doc=direct_issue, user=manager))
        self.assertTrue(frappe.has_permission("Issue", "read", doc=indirect_issue, user=manager))
        self.assertFalse(frappe.has_permission("Issue", "read", doc=outsider_issue, user=manager))
        self.assertFalse(frappe.has_permission("Issue", "write", doc=indirect_issue, user=manager))

        previous = frappe.session.user
        frappe.set_user(manager)
        try:
            listed = set(frappe.get_list("Issue", pluck="name"))
            rest_listed = {row["name"] for row in client_get_list("Issue", fields=["name"])}
        finally:
            frappe.set_user(previous)
        self.assertIn(direct_issue.name, listed)
        self.assertIn(indirect_issue.name, listed)
        self.assertNotIn(outsider_issue.name, listed)
        self.assertIn(direct_issue.name, rest_listed)
        self.assertIn(indirect_issue.name, rest_listed)
        self.assertNotIn(outsider_issue.name, rest_listed)

    def test_support_team_and_system_manager_retain_standard_access(self):
        employee_user = self._user("regular")
        employee = self._employee("regular", employee_user)
        issue = self._issue(employee_user)
        support = self._user("support", ["Support Team"])
        admin = self._user("admin", ["System Manager"])
        issue_communication = self._communication(issue)
        unrelated_communication = self._communication()
        self.assertTrue(frappe.has_permission("Issue", "read", doc=issue, user=support))
        self.assertTrue(frappe.has_permission("Issue", "write", doc=issue, user=support))
        self.assertTrue(
            frappe.has_permission("Communication", "read", doc=issue_communication, user=support)
        )
        self.assertFalse(
            frappe.has_permission(
                "Communication", "read", doc=unrelated_communication, user=support
            )
        )
        reply = frappe.get_doc(
            {
                "doctype": "Communication",
                "communication_type": "Communication",
                "communication_medium": "Chat",
                "status": "Linked",
                "sent_or_received": "Sent",
                "reference_doctype": "Issue",
                "reference_name": issue.name,
            }
        )
        unrelated_reply = frappe.get_doc(
            {
                "doctype": "Communication",
                "communication_type": "Communication",
                "communication_medium": "Chat",
                "status": "Linked",
                "sent_or_received": "Sent",
                "reference_doctype": "User",
                "reference_name": employee_user,
            }
        )
        self.assertTrue(frappe.has_permission("Communication", "create", doc=reply, user=support))
        self.assertTrue(frappe.has_permission("Communication", "write", doc=reply, user=support))
        self.assertFalse(
            frappe.has_permission("Communication", "create", doc=unrelated_reply, user=support)
        )
        self.assertTrue(frappe.has_permission("Issue", "read", doc=issue, user=admin))
        self.assertTrue(frappe.has_permission("Issue", "write", doc=issue, user=admin))
        self.assertTrue(frappe.has_permission("Issue", "create", user=admin))
        manager_permissions = frappe.permissions.get_role_permissions("Issue", user=admin)
        for permission in (
            "read",
            "write",
            "create",
            "delete",
            "print",
            "email",
            "export",
            "share",
            "report",
            "select",
        ):
            self.assertTrue(manager_permissions[permission], permission)
        self.assertFalse(frappe.db.exists("Employee", {"user_id": admin}))
        previous = frappe.session.user
        frappe.set_user(admin)
        try:
            system_manager_issue = frappe.get_doc(
                {
                    "doctype": "Issue",
                    "subject": f"System Manager access test {self.token}",
                    "description": "Created without an Employee link",
                }
            ).insert()
        finally:
            frappe.set_user(previous)
        self.assertFalse(system_manager_issue.custom_rahkaran_employee)
        self.assertEqual(frappe.db.get_value("Employee", employee.name, "user_id"), employee_user)

    def test_unmapped_employee_cannot_create_and_reports_to_cycle_is_rejected(self):
        unmapped = self._user("unmapped")
        self.assertFalse(frappe.has_permission("Issue", "create", user=unmapped))
        mapped = self._user("cycle")
        own_employee = self._employee("cycle", mapped)
        with patch(
            "frappe_rahkaran.permissions.issue.get_descendant_employees",
            return_value=({"unsafe-descendant"}, True),
        ):
            from frappe_rahkaran.permissions.issue import _accessible_employee_names

            self.assertEqual(_accessible_employee_names(mapped), {own_employee.name})
        with patch("frappe_rahkaran.organization.frappe.db.get_value", return_value="A"):
            with self.assertRaises(frappe.ValidationError):
                validate_reports_to_chain(SimpleNamespace(name="A", reports_to="B"))

    def test_issue_list_query_is_restricted_to_user_and_descendants(self):
        manager = self._user("query-manager")
        report_user = self._user("query-report")
        manager_employee = self._employee("query-manager", manager)
        report_employee = self._employee("query-report", report_user, manager_employee.name)
        from frappe_rahkaran.permissions.issue import get_issue_permission_query_conditions

        query = get_issue_permission_query_conditions(manager)
        self.assertIn("custom_rahkaran_employee", query)
        self.assertIn(frappe.db.escape(report_employee.name), query)
