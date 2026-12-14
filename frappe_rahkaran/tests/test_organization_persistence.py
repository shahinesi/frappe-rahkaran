"""Frappe integration tests for organization tree persistence."""

import json
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase

from frappe_rahkaran.sync.organization import build_organization_graph
from frappe_rahkaran.sync.organization_persistence import (
    DOCTYPE,
    link_organization_employees,
    persist_organization_graph,
    sync_employee_organization,
    sync_standard_departments_and_designations,
)


class TestOrganizationPersistence(FrappeTestCase):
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
        self.token = uuid4().hex

    def _graph(self):
        return build_organization_graph(
            [
                {
                    "NodeKey": f"unit-{self.token}",
                    "ParentKey": "",
                    "NodeType": "raw-unit",
                    "NodeTitle": "واحد",
                },
                {
                    "NodeKey": f"post-{self.token}",
                    "ParentKey": f"unit-{self.token}",
                    "NodeType": "raw-post",
                    "NodeTitle": "پست",
                },
                {
                    "NodeKey": f"occupant-a-{self.token}",
                    "ParentKey": f"post-{self.token}",
                    "NodeType": "raw-occupant",
                    "EmployeeCode": f"code-{self.token}",
                },
                {
                    "NodeKey": f"occupant-b-{self.token}",
                    "ParentKey": f"post-{self.token}",
                    "NodeType": "raw-occupant",
                    "EmployeeCode": f"code2-{self.token}",
                },
                {
                    "NodeKey": f"vacant-post-{self.token}",
                    "ParentKey": f"unit-{self.token}",
                    "NodeType": "raw-post",
                },
            ]
        )

    def test_dry_run_is_read_only_and_real_sync_is_idempotent(self):
        graph = self._graph()
        planned = persist_organization_graph(graph, dry_run=True)
        self.assertEqual(planned["created"], 5)
        self.assertFalse(frappe.db.exists(DOCTYPE, f"unit-{self.token}"))

        first = persist_organization_graph(graph)
        second = persist_organization_graph(graph)
        self.assertEqual(first["created"], 5)
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["unchanged"], 5)
        self.assertEqual(frappe.db.count(DOCTYPE, {"node_key": ["like", f"%{self.token}"]}), 5)
        post = frappe.get_doc(DOCTYPE, f"post-{self.token}")
        self.assertEqual(post.node_type, "raw-post")
        self.assertTrue(post.is_group)
        self.assertEqual(
            post.lft + 1, frappe.db.get_value(DOCTYPE, f"occupant-a-{self.token}", "lft")
        )
        vacant = frappe.get_doc(DOCTYPE, f"vacant-post-{self.token}")
        self.assertEqual(vacant.employee_code, None)
        self.assertFalse(vacant.is_group)
        self.assertEqual(json.loads(vacant.source_data)["NodeKey"], vacant.node_key)

    def test_missing_parent_reference_is_preserved_as_unlinked_root(self):
        graph = build_organization_graph(
            [
                {
                    "NodeKey": f"orphan-{self.token}",
                    "ParentKey": f"absent-{self.token}",
                    "NodeType": "raw-unknown",
                }
            ]
        )
        result = persist_organization_graph(graph)
        doc = frappe.get_doc(DOCTYPE, f"orphan-{self.token}")
        self.assertEqual(result["missing_parent_nodes"], 1)
        self.assertEqual(doc.parent_key, f"absent-{self.token}")
        self.assertFalse(doc.parent_node)
        self.assertEqual(doc.node_type, "raw-unknown")

    def test_employee_occupant_link_uses_exact_textual_employee_number(self):
        code = f"EMP-{self.token}"
        employee = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": "Synthetic",
                "employee_number": code,
                "company": self.company,
                "gender": self.gender,
                "date_of_birth": "1990-01-01",
                "date_of_joining": "2020-01-01",
                "status": "Active",
            }
        ).insert(ignore_permissions=True)
        graph = build_organization_graph(
            [
                {
                    "NodeKey": f"occupant-{self.token}",
                    "ParentKey": "",
                    "NodeType": "raw-occupant",
                    "EmployeeCode": code,
                }
            ]
        )
        persist_organization_graph(graph)
        result = link_organization_employees(graph)
        self.assertEqual(result["linked"], 1)
        node_name = f"occupant-{self.token}"
        self.assertEqual(frappe.db.get_value(DOCTYPE, node_name, "employee"), employee.name)

        vacated = build_organization_graph(
            [
                {
                    "NodeKey": node_name,
                    "ParentKey": "",
                    "NodeType": "raw-occupant",
                    "EmployeeCode": "",
                }
            ]
        )
        persist_organization_graph(vacated)
        cleared = link_organization_employees(vacated)
        self.assertEqual(cleared["cleared"], 1)
        self.assertFalse(frappe.db.get_value(DOCTYPE, node_name, "employee"))

    def test_absent_occupant_link_is_preserved_unless_complete_snapshot_is_attested(self):
        code = f"EMP-STALE-{self.token}"
        employee = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": "Synthetic",
                "employee_number": code,
                "company": self.company,
                "gender": self.gender,
                "date_of_birth": "1990-01-01",
                "date_of_joining": "2020-01-01",
                "status": "Active",
            }
        ).insert(ignore_permissions=True)
        occupant_name = f"stale-occupant-{self.token}"
        old_snapshot = build_organization_graph(
            [
                {
                    "NodeKey": occupant_name,
                    "ParentKey": "",
                    "NodeType": "raw-occupant",
                    "EmployeeCode": code,
                }
            ]
        )
        persist_organization_graph(old_snapshot)
        self.assertEqual(link_organization_employees(old_snapshot)["linked"], 1)
        self.assertEqual(frappe.db.get_value(DOCTYPE, occupant_name, "employee"), employee.name)

        current_snapshot = build_organization_graph(
            [{"NodeKey": f"unit-{self.token}", "ParentKey": "", "NodeType": "raw-unit"}]
        )
        persist_organization_graph(current_snapshot)
        self.assertEqual(link_organization_employees(current_snapshot)["linked"], 0)
        self.assertEqual(frappe.db.get_value(DOCTYPE, occupant_name, "employee"), employee.name)

        dry_run = persist_organization_graph(current_snapshot, dry_run=True, complete_snapshot=True)
        # A live Frappe site may already contain other linked organization
        # nodes; this test only requires that its own stale link is included.
        self.assertGreaterEqual(dry_run["stale_employee_links_cleared"], 1)
        self.assertEqual(frappe.db.get_value(DOCTYPE, occupant_name, "employee"), employee.name)

        complete_result = persist_organization_graph(current_snapshot, complete_snapshot=True)
        self.assertGreaterEqual(complete_result["stale_employee_links_cleared"], 1)
        self.assertFalse(frappe.db.get_value(DOCTYPE, occupant_name, "employee"))
        self.assertFalse(frappe.db.get_value(DOCTYPE, occupant_name, "employee"))
        self.assertTrue(frappe.db.exists(DOCTYPE, occupant_name))

    def test_standard_hr_organization_is_idempotent_and_uses_exact_parent_keys(self):
        manager_code = f"ORG-M-{self.token}"
        employee_code = f"ORG-E-{self.token}"
        manager_user = frappe.get_doc(
            {
                "doctype": "User",
                "email": f"manager-{self.token}@example.test",
                "first_name": "Preserve Manager User",
                "user_type": "System User",
                "enabled": 1,
            }
        ).insert(ignore_permissions=True)
        manager = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": "Manager",
                "employee_number": manager_code,
                "company": self.company,
                "gender": self.gender,
                "date_of_birth": "1990-01-01",
                "date_of_joining": "2020-01-01",
                "status": "Active",
                "user_id": manager_user.name,
            }
        ).insert(ignore_permissions=True)
        employee = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": "Employee",
                "employee_number": employee_code,
                "company": self.company,
                "gender": self.gender,
                "date_of_birth": "1990-01-01",
                "date_of_joining": "2020-01-01",
                "status": "Active",
            }
        ).insert(ignore_permissions=True)
        user_before = frappe.db.get_value("User", manager_user.name, "first_name")
        roles_before = frappe.get_all(
            "Has Role", filters={"parent": manager_user.name}, pluck="role"
        )

        graph = build_organization_graph(
            [
                {
                    "NodeKey": f"unit-a-{self.token}",
                    "ParentKey": "",
                    "NodeType": "واحد",
                    "DepartmentCode": "001",
                    "DepartmentTitle": "واحد تکراری",
                },
                {
                    "NodeKey": f"unit-b-{self.token}",
                    "ParentKey": "",
                    "NodeType": "واحد",
                    "DepartmentCode": "002",
                    "DepartmentTitle": "واحد تکراری",
                },
                {
                    "NodeKey": f"post-manager-{self.token}",
                    "ParentKey": f"unit-a-{self.token}",
                    "NodeType": "پست",
                    "PostCode": "P1",
                    "PostTitle": "پست مدیر",
                },
                {
                    "NodeKey": f"post-employee-{self.token}",
                    "ParentKey": f"post-manager-{self.token}",
                    "NodeType": "پست",
                    "PostCode": "P2",
                    "PostTitle": "پست کارمند",
                },
                {
                    "NodeKey": f"occupant-manager-{self.token}",
                    "ParentKey": f"post-manager-{self.token}",
                    "NodeType": "متصدی",
                    "EmployeeCode": manager_code,
                    "EmployeeName": "مدیر آزمایشی",
                    "DepartmentCode": "001",
                    "JobTitle": "مدیر واقعی",
                },
                {
                    "NodeKey": f"occupant-employee-{self.token}",
                    "ParentKey": f"post-employee-{self.token}",
                    "NodeType": "متصدی",
                    "EmployeeCode": employee_code,
                    "EmployeeName": "کارمند آزمایشی",
                    "DepartmentCode": "001",
                    "JobTitle": "کارشناس واقعی",
                },
            ]
        )

        standard = sync_standard_departments_and_designations(graph, self.company)
        applied = sync_employee_organization(
            graph,
            self.company,
            standard["department_map"],
            standard["designation_map"],
        )
        self.assertEqual(standard["departments_created"], 2)
        self.assertEqual(standard["designations_created"], 2)
        self.assertEqual(applied["department_links_updated"], 2)
        self.assertEqual(applied["designation_links_updated"], 2)
        self.assertEqual(applied["reports_to_updated"], 1)
        self.assertEqual(
            frappe.db.get_value("Employee", employee.name, "department"),
            standard["department_map"][f"unit-a-{self.token}"],
        )
        self.assertEqual(
            frappe.db.get_value("Employee", employee.name, "designation"), "کارشناس واقعی"
        )
        self.assertEqual(frappe.db.get_value("Employee", employee.name, "reports_to"), manager.name)
        dept_a = frappe.get_doc("Department", standard["department_map"][f"unit-a-{self.token}"])
        dept_b = frappe.get_doc("Department", standard["department_map"][f"unit-b-{self.token}"])
        self.assertNotEqual(dept_a.name, dept_b.name)
        self.assertIn(f"unit-a-{self.token}", dept_a.department_name)
        self.assertIn(f"unit-b-{self.token}", dept_b.department_name)
        self.assertEqual(frappe.db.get_value("User", manager_user.name, "first_name"), user_before)
        self.assertEqual(
            frappe.get_all("Has Role", filters={"parent": manager_user.name}, pluck="role"),
            roles_before,
        )

        repeated = sync_standard_departments_and_designations(graph, self.company)
        reapplied = sync_employee_organization(
            graph,
            self.company,
            repeated["department_map"],
            repeated["designation_map"],
        )
        self.assertEqual(repeated["departments_created"], 0)
        self.assertEqual(repeated["departments_updated"], 0)
        self.assertEqual(repeated["designations_created"], 0)
        self.assertEqual(reapplied["department_links_updated"], 0)
        self.assertEqual(reapplied["designation_links_updated"], 0)
        self.assertEqual(reapplied["reports_to_updated"], 0)
