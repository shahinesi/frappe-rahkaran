"""Frappe integration tests for organization tree persistence."""

import json
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase

from frappe_rahkaran.api import _sort_chart_nodes_by_source_order
from frappe_rahkaran.install import ensure_office_profile_defaults
from frappe_rahkaran.sync.organization import build_organization_graph
from frappe_rahkaran.sync.organization_persistence import (
    DOCTYPE,
    _post_responsibility_rank,
    _resolve_ancestor_manager,
    _sync_branches,
    _sync_employee_group_memberships,
    link_organization_employees,
    persist_organization_graph,
    sync_employee_organization,
    sync_employment_types,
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

    def test_vacant_unit_head_uses_unique_higher_responsibility_substitute(self):
        nodes = {
            "root": {"NodeKey": "root", "ParentKey": None, "NodeType": "واحد"},
            "customer-unit": {
                "NodeKey": "customer-unit", "ParentKey": "root", "NodeType": "واحد",
                "DepartmentCode": "UNIT-A",
            },
            "chair": {
                "NodeKey": "chair", "ParentKey": "customer-unit", "NodeType": "پست",
                "PostTitle": "رئیس امور مشتریان",
            },
            "senior-specialist": {
                "NodeKey": "senior-specialist", "ParentKey": "customer-unit", "NodeType": "پست",
                "PostTitle": "مسئول ارشد ارتباط با مشتریان*",
            },
            "responsible": {
                "NodeKey": "responsible", "ParentKey": "customer-unit", "NodeType": "پست",
                "PostTitle": "ارشد امور مشتریان",
            },
            "customer-response": {
                "NodeKey": "customer-response", "ParentKey": "responsible", "NodeType": "پست",
                "PostTitle": "کارمند پاسخگو و پیگیری شکایت",
            },
            "ceo-post": {
                "NodeKey": "ceo-post", "ParentKey": "root", "NodeType": "پست",
                "PostTitle": "مدیرعامل",
            },
        }
        occupants = {
            "senior-specialist": [{"EmployeeCode": "LEAD", "JobGroupCode": "13"}],
            "responsible": [
                {"EmployeeCode": "RESP-1", "JobGroupCode": "8"},
                {"EmployeeCode": "RESP-2", "JobGroupCode": "8"},
            ],
            "customer-response": [{"EmployeeCode": "STAFF", "JobGroupCode": "5"}],
            "ceo-post": [{"EmployeeCode": "CEO", "JobGroupCode": "19"}],
        }
        by_post = {key: value for key, value in occupants.items()}
        employees = {
            code: [SimpleNamespace(name=name)]
            for code, name in {
                "LEAD": "Employee Lead",
                "RESP-1": "Employee Responsible One",
                "RESP-2": "Employee Responsible Two",
                "STAFF": "Employee Staff",
                "CEO": "Employee CEO",
            }.items()
        }
        posts_by_unit = {
            "customer-unit": ["chair", "senior-specialist", "responsible", "customer-response"],
            "root": ["ceo-post"],
        }
        direct_posts = {
            "customer-unit": ["chair", "senior-specialist", "responsible"],
            "root": ["ceo-post"],
        }

        self.assertEqual(_post_responsibility_rank(nodes["senior-specialist"]["PostTitle"]), 2)
        self.assertEqual(_post_responsibility_rank(nodes["responsible"]["PostTitle"]), 3)
        self.assertEqual(_post_responsibility_rank("مدیر عامل"), 0)
        self.assertEqual(_post_responsibility_rank("مدیرQHSE"), 0)
        self.assertEqual(_post_responsibility_rank("صندوقدار"), 5)
        self.assertIsNone(_post_responsibility_rank("معاونت مالی و اداری"))
        manager, issue, interim = _resolve_ancestor_manager(
            nodes["customer-response"], nodes, by_post, employees, "Employee Staff",
            occupant=occupants["customer-response"][0], direct_posts_by_unit=direct_posts,
            posts_by_unit=posts_by_unit,
        )
        self.assertEqual(manager, "Employee Lead")
        self.assertIsNone(issue)
        self.assertTrue(interim)

        manager, issue, interim = _resolve_ancestor_manager(
            nodes["responsible"], nodes, by_post, employees, "Employee Responsible One",
            occupant=occupants["responsible"][0], direct_posts_by_unit=direct_posts,
            posts_by_unit=posts_by_unit,
        )
        self.assertEqual(manager, "Employee Lead")
        self.assertIsNone(issue)
        self.assertTrue(interim)

        manager, issue, interim = _resolve_ancestor_manager(
            nodes["senior-specialist"], nodes, by_post, employees, "Employee Lead",
            occupant=occupants["senior-specialist"][0], direct_posts_by_unit=direct_posts,
            posts_by_unit=posts_by_unit,
        )
        self.assertEqual(manager, "Employee CEO")
        self.assertIsNone(issue)
        self.assertTrue(interim)

    def test_profile_mapping_defaults_fill_gaps_without_overwriting_custom_values(self):
        settings = frappe.get_single("Rahkaran Settings")
        settings.db_set(
            {
                "employee_field_mapping": json.dumps(
                    {
                        "employee_status": "employeeStatusTitle",
                        "date_of_birth": "dateOfBirth",
                    }
                ),
                "employee_report_path": "/DataSources/007_ActiveEmployeeList",
                "employee_report_title": "ActiveEmployees",
                "active_status_values": '["فعال"]',
                "inactive_status_values": "[]",
                "organization_field_mapping": json.dumps(
                    {"post_code": "ConfiguredPostCode", "employee_number": "EmployeeCode"}
                ),
                "branch_cost_center_mapping": json.dumps(
                    {
                        "custom-cost-center": {
                            "branch": "Custom Store",
                            "ancestor_department_codes": ["X"],
                        }
                    }
                ),
                "mapping_defaults_version": 1,
            },
            update_modified=False,
        )

        ensure_office_profile_defaults()

        settings = frappe.get_single("Rahkaran Settings")
        employee_mapping = json.loads(settings.employee_field_mapping)
        organization_mapping = json.loads(settings.organization_field_mapping)
        branch_mapping = json.loads(settings.branch_cost_center_mapping)
        self.assertEqual(employee_mapping["employee_status"], "stateTitle")
        self.assertEqual(employee_mapping["inactive_date"], "inactiveDatePersian")
        self.assertEqual(employee_mapping["employee_id"], "id")
        self.assertEqual(employee_mapping["employment_type_id"], "employmentTypeId")
        self.assertEqual(organization_mapping["post_code"], "ConfiguredPostCode")
        self.assertEqual(organization_mapping["post_title"], "PostTitle")
        self.assertEqual(organization_mapping["employee_number"], "EmployeeCode")
        self.assertEqual(organization_mapping["employee_grade_code"], "JobGroupCode")
        self.assertEqual(organization_mapping["employee_group"], "JobClassTitle")
        self.assertEqual(branch_mapping["custom-cost-center"]["branch"], "Custom Store")
        self.assertIn("202108-فروش داخلی-سالن فروش فرش ساری", branch_mapping)
        self.assertEqual(settings.mapping_defaults_version, 4)
        self.assertEqual(settings.active_status_values, '["فعال", "جدید"]')
        self.assertEqual(settings.employee_report_path, "/DataSources/009_EmployeeStatusList")
        self.assertEqual(settings.employee_report_title, "EmployeeStatuses")
        self.assertEqual(settings.inactive_status_values, '["غیر فعال"]')
        self.assertEqual(employee_mapping["gender"], "gender")
        self.assertEqual(employee_mapping["gender_title"], "genderTitle")
        self.assertEqual(employee_mapping["date_of_birth"], "birthDatePersian")

    def test_profile_preserves_custom_employee_report(self):
        settings = frappe.get_single("Rahkaran Settings")
        settings.db_set(
            {"employee_report_path": "/DataSources/CustomEmployees",
             "employee_report_title": "CustomSection"},
            update_modified=False,
        )
        ensure_office_profile_defaults()
        settings = frappe.get_single("Rahkaran Settings")
        self.assertEqual(settings.employee_report_path, "/DataSources/CustomEmployees")
        self.assertEqual(settings.employee_report_title, "CustomSection")

    def test_profile_repairs_only_known_corrupted_cost_center_pattern(self):
        from frappe_rahkaran.sync.organization_persistence import DEFAULT_COST_CENTER_CODE_PATTERN

        settings = frappe.get_single("Rahkaran Settings")
        settings.db_set(
            "cost_center_code_pattern",
            "^(?P<code>[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)-(?P.+)$</code>",
            update_modified=False,
        )
        ensure_office_profile_defaults()
        self.assertEqual(
            frappe.get_single("Rahkaran Settings").cost_center_code_pattern,
            DEFAULT_COST_CENTER_CODE_PATTERN,
        )
        settings.db_set(
            "cost_center_code_pattern", r"(?P<code>\d+):(?P<name>.+)", update_modified=False
        )
        ensure_office_profile_defaults()
        self.assertEqual(
            frappe.get_single("Rahkaran Settings").cost_center_code_pattern,
            r"(?P<code>\d+):(?P<name>.+)",
        )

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

    def test_tree_persistence_keeps_eight_levels(self):
        rows = []
        parent = ""
        keys = []
        for depth in range(1, 9):
            key = f"deep-{self.token}-{depth}"
            node_type = "واحد" if depth <= 3 else "پست"
            rows.append(
                {
                    "NodeKey": key,
                    "ParentKey": parent,
                    "NodeType": node_type,
                    "DepartmentCode": key if node_type == "واحد" else None,
                    "DepartmentTitle": f"واحد سطح {depth}" if node_type == "واحد" else None,
                    "PostCode": key if node_type == "پست" else None,
                    "PostTitle": f"پست سطح {depth}" if node_type == "پست" else None,
                }
            )
            keys.append(key)
            parent = key

        graph = build_organization_graph(rows)
        persisted = persist_organization_graph(graph)
        self.assertEqual(graph["node_count"], 8)
        self.assertEqual(persisted["created"], 8)
        for index in range(len(keys) - 1):
            parent_key, child_key = keys[index], keys[index + 1]
            self.assertEqual(frappe.db.get_value(DOCTYPE, child_key, "parent_node"), parent_key)
        nodes = [frappe.get_doc(DOCTYPE, key) for key in keys]
        self.assertTrue(all(node.lft < node.rgt for node in nodes))
        self.assertTrue(all(nodes[index].lft < nodes[index + 1].lft for index in range(7)))

    def test_source_order_is_recursive_and_preserved_for_tree_and_chart(self):
        from frappe_rahkaran.api import get_organization_tree_nodes

        root = f"root-{self.token}"
        first_unit = f"unit-z-{self.token}"
        second_unit = f"unit-a-{self.token}"
        first_post = f"post-z-{self.token}"
        second_post = f"post-a-{self.token}"
        first_employee = f"employee-z-{self.token}"
        second_employee = f"employee-a-{self.token}"
        graph = build_organization_graph(
            [
                {"NodeKey": root, "ParentKey": "", "NodeType": "واحد"},
                {"NodeKey": first_unit, "ParentKey": root, "NodeType": "واحد"},
                {"NodeKey": second_unit, "ParentKey": root, "NodeType": "واحد"},
                {"NodeKey": first_post, "ParentKey": first_unit, "NodeType": "پست"},
                {"NodeKey": second_post, "ParentKey": second_unit, "NodeType": "پست"},
                {
                    "NodeKey": first_employee,
                    "ParentKey": first_post,
                    "NodeType": "متصدی",
                    "EmployeeCode": f"Z-{self.token}",
                },
                {
                    "NodeKey": second_employee,
                    "ParentKey": second_post,
                    "NodeType": "متصدی",
                    "EmployeeCode": f"A-{self.token}",
                },
            ]
        )

        persist_organization_graph(graph)
        persisted_order = frappe.get_all(
            DOCTYPE,
            filters={"node_key": ["in", list(graph["nodes"])]},
            fields=["node_key", "source_order"],
            order_by="source_order asc",
        )
        self.assertEqual(
            [row.node_key for row in persisted_order],
            [
                root,
                first_unit,
                first_post,
                first_employee,
                second_unit,
                second_post,
                second_employee,
            ],
        )
        tree_children = get_organization_tree_nodes(DOCTYPE, root)
        self.assertEqual(
            [row.value for row in tree_children],
            [first_unit, second_unit],
        )

        cards = [
            {"id": f"Employee {self.token} Z", "name": "Z"},
            {"id": f"Employee {self.token} A", "name": "A"},
            {"id": f"Employee {self.token} Manual", "name": "Manual"},
        ]
        ordered_cards = _sort_chart_nodes_by_source_order(
            cards,
            {
                cards[0]["id"]: 4,
                cards[1]["id"]: 2,
            },
        )
        self.assertEqual(
            [card["name"] for card in ordered_cards],
            ["A", "Z", "Manual"],
        )

    def test_hrms_chart_endpoint_orders_by_linked_rahkaran_nodes(self):
        from frappe_rahkaran.api import (
            get_all_organizational_chart_nodes,
            get_organizational_chart_children,
        )

        cards = [
            {"id": "Employee Z", "name": "Z"},
            {"id": "Employee A", "name": "A"},
        ]
        with (
            patch(
                "hrms.hr.page.organizational_chart.organizational_chart.get_children",
                return_value=cards,
            ),
            patch(
                "hrms.hr.page.organizational_chart.organizational_chart.get_all_nodes",
                return_value=cards,
            ),
            patch("frappe_rahkaran.api.frappe.db.has_column", return_value=True),
            patch(
                "frappe_rahkaran.api.frappe.get_all",
                return_value=[
                    {"employee": "Employee A", "source_order": 3, "lft": 50},
                    {"employee": "Employee Z", "source_order": 12, "lft": 20},
                ],
            ),
        ):
            result = get_organizational_chart_children("شهرفرش", "Manager")
            expand_all = get_all_organizational_chart_nodes("شهرفرش")

        self.assertEqual([card["id"] for card in result], ["Employee A", "Employee Z"])
        self.assertEqual([card["id"] for card in expand_all], ["Employee A", "Employee Z"])

    def test_hrms_chart_order_uses_existing_nested_set_before_next_sync(self):
        from frappe_rahkaran.api import _sort_hrms_chart_nodes

        cards = [
            {"id": "Employee Z", "name": "Z"},
            {"id": "Employee A", "name": "A"},
        ]
        with patch(
            "frappe_rahkaran.api.frappe.get_all",
            return_value=[
                {"employee": "Employee A", "source_order": None, "lft": 3},
                {"employee": "Employee Z", "source_order": None, "lft": 12},
            ],
        ):
            ordered = _sort_hrms_chart_nodes(cards)

        self.assertEqual([card["id"] for card in ordered], ["Employee A", "Employee Z"])

    def test_ordinary_employee_does_not_escalate_past_ambiguous_path_to_parent_unit(self):
        post = {"NodeKey": "employee-post", "ParentKey": "vacant-post"}
        nodes = {
            "vacant-post": {
                "NodeKey": "vacant-post",
                "ParentKey": "manager-post",
                "NodeType": "پست",
            },
            "manager-post": {"NodeKey": "manager-post", "ParentKey": "unit", "NodeType": "پست"},
            "unit": {"NodeKey": "unit", "ParentKey": "upper-manager-post", "NodeType": "واحد"},
            "upper-manager-post": {
                "NodeKey": "upper-manager-post",
                "ParentKey": "root",
                "NodeType": "پست",
            },
            "root": {"NodeKey": "root", "ParentKey": None, "NodeType": "واحد"},
        }
        occupants = {
            "manager-post": [
                {"EmployeeCode": "MANAGER-1"},
                {"EmployeeCode": "MANAGER-2"},
            ]
        }
        employees = {
            "MANAGER-1": [SimpleNamespace(name="Employee 1")],
            "MANAGER-2": [SimpleNamespace(name="Employee 2")],
            "UPPER-MANAGER": [SimpleNamespace(name="Employee Manager")],
        }
        occupants["upper-manager-post"] = [{"EmployeeCode": "UPPER-MANAGER"}]

        manager, issue, interim = _resolve_ancestor_manager(
            post, nodes, occupants, employees, "Employee 3"
        )

        self.assertIsNone(manager)
        self.assertTrue(issue)
        self.assertFalse(interim)

    def test_ordinary_employee_does_not_use_parent_unit_sibling_post(self):
        nodes = {
            "organization-root": {
                "NodeKey": "organization-root",
                "ParentKey": None,
                "NodeType": "واحد",
            },
            "unit-parent": {
                "NodeKey": "unit-parent",
                "ParentKey": "organization-root",
                "NodeType": "واحد",
            },
            "unit-child": {
                "NodeKey": "unit-child",
                "ParentKey": "unit-parent",
                "NodeType": "واحد",
            },
            "post-unit-owner": {
                "NodeKey": "post-unit-owner",
                "ParentKey": "unit-parent",
                "NodeType": "پست",
                # This is not a same-unit manager; sibling titles are not used.
                "PostTitle": "کارشناس",
            },
            "post-employee": {
                "NodeKey": "post-employee",
                "ParentKey": "unit-child",
                "NodeType": "پست",
                "PostTitle": "مدیر ارشد",
            },
        }
        occupants = {
            "post-unit-owner": [{"EmployeeCode": "MGR-1"}],
        }
        employees = {
            "MGR-1": [SimpleNamespace(name="Employee Manager")],
        }
        direct_posts = {"unit-parent": ["post-unit-owner"], "unit-child": ["post-employee"]}

        manager, issue, interim = _resolve_ancestor_manager(
            nodes["post-employee"],
            nodes,
            occupants,
            employees,
            "Employee Report",
            direct_posts_by_unit=direct_posts,
        )

        self.assertIsNone(manager)
        self.assertTrue(issue)
        self.assertFalse(interim)

    def test_root_unit_post_is_not_assigned_as_manager_for_sibling_units(self):
        nodes = {
            "unit-parent": {
                "NodeKey": "unit-parent",
                "ParentKey": "unit-top",
                "NodeType": "واحد",
            },
            "unit-child": {
                "NodeKey": "unit-child",
                "ParentKey": "unit-parent",
                "NodeType": "واحد",
            },
            "post-owner-candidate": {
                "NodeKey": "post-owner-candidate",
                "ParentKey": "unit-parent",
                "NodeType": "پست",
            },
            "post-other-candidate": {
                "NodeKey": "post-other-candidate",
                "ParentKey": "unit-parent",
                "NodeType": "پست",
            },
            "post-employee": {
                "NodeKey": "post-employee",
                "ParentKey": "unit-child",
                "NodeType": "پست",
            },
        }

        nodes["unit-parent"]["ParentKey"] = "unit-top"
        nodes["unit-top"] = {"NodeKey": "unit-top", "ParentKey": None, "NodeType": "واحد"}
        nodes["post-top"] = {"NodeKey": "post-top", "ParentKey": "unit-top", "NodeType": "پست"}
        # A unique post under the organization root is a sibling of the units,
        # not evidence that it manages every employee in those units.
        manager, issue, interim = _resolve_ancestor_manager(
            nodes["post-employee"], nodes, {"post-top": [{"EmployeeCode": "MGR-TOP"}]},
            {"MGR-TOP": [SimpleNamespace(name="Upper Manager")]},
            "Employee Report",
            direct_posts_by_unit={
                "unit-top": ["post-top"],
                "unit-parent": ["post-owner-candidate", "post-other-candidate"],
            },
        )
        self.assertIsNone(manager)
        self.assertTrue(issue)
        self.assertFalse(interim)

    def test_only_selected_unit_leader_can_escalate_after_vacancy(self):
        nodes = {
            "unit-top": {
                "NodeKey": "unit-top",
                "ParentKey": "organization-root",
                "NodeType": "واحد",
            },
            "organization-root": {
                "NodeKey": "organization-root",
                "ParentKey": None,
                "NodeType": "واحد",
            },
            "unit-middle": {
                "NodeKey": "unit-middle",
                "ParentKey": "unit-top",
                "NodeType": "واحد",
            },
            "unit-leaf": {
                "NodeKey": "unit-leaf",
                "ParentKey": "unit-middle",
                "NodeType": "واحد",
            },
            "post-top": {
                "NodeKey": "post-top",
                "ParentKey": "unit-top",
                "NodeType": "پست",
            },
            "post-vacant": {
                "NodeKey": "post-vacant",
                "ParentKey": "unit-middle",
                "NodeType": "پست",
            },
            "post-employee": {
                "NodeKey": "post-employee",
                "ParentKey": "unit-leaf",
                "NodeType": "پست",
            },
        }

        manager, issue, interim = _resolve_ancestor_manager(
            nodes["post-employee"],
            nodes,
            {
                "post-top": [{"EmployeeCode": "MGR-1"}],
                "post-employee": [{"EmployeeCode": "EMP-1"}],
            },
            {
                "MGR-1": [SimpleNamespace(name="Employee Manager")],
                "EMP-1": [SimpleNamespace(name="Employee Report")],
            },
            "Employee Report",
            direct_posts_by_unit={
                "unit-top": ["post-top"],
                "unit-middle": ["post-vacant"],
                "unit-leaf": ["post-employee"],
            },
        )

        self.assertIsNone(manager)
        self.assertTrue(issue)
        self.assertFalse(interim)

        manager, issue, interim = _resolve_ancestor_manager(
            nodes["post-employee"],
            nodes,
            {
                "post-top": [{"EmployeeCode": "MGR-1"}],
                "post-employee": [{"EmployeeCode": "EMP-1"}],
            },
            {"MGR-1": [SimpleNamespace(name="Employee Manager", reports_to="Higher Manager")]},
            "Employee Report",
            direct_posts_by_unit={
                "unit-top": ["post-top"],
                "unit-middle": ["post-vacant"],
                "unit-leaf": ["post-employee"],
            },
        )

        self.assertIsNone(manager)
        self.assertTrue(issue)
        self.assertFalse(interim)

    def test_complete_sync_clears_root_interim_manager_without_losing_other_fields(self):
        def make_employee(code, name, reports_to=None, interim=0):
            return frappe.get_doc(
                {
                    "doctype": "Employee",
                    "first_name": name,
                    "employee_number": code,
                    "company": self.company,
                    "gender": self.gender,
                    "date_of_birth": "1990-01-01",
                    "date_of_joining": "2020-01-01",
                    "status": "Active",
                    "reports_to": reports_to,
                    "custom_rahkaran_interim_manager": interim,
                }
            ).insert(ignore_permissions=True)

        manager = make_employee(f"ORG-ROOT-{self.token}", "Root Manager")
        employee = make_employee(
            f"ORG-REPORT-{self.token}",
            "Organization Report",
            reports_to=manager.name,
            interim=1,
        )
        graph = build_organization_graph(
            [
                {
                    "NodeKey": "organization-root",
                    "ParentKey": "",
                    "NodeType": "واحد",
                },
                {
                    "NodeKey": "management-unit",
                    "ParentKey": "organization-root",
                    "NodeType": "واحد",
                },
                {
                    "NodeKey": "top-manager-post",
                    "ParentKey": "management-unit",
                    "NodeType": "پست",
                },
                {
                    "NodeKey": "top-manager",
                    "ParentKey": "top-manager-post",
                    "NodeType": "متصدی",
                    "EmployeeCode": manager.employee_number,
                },
                {
                    "NodeKey": "employee-unit",
                    "ParentKey": "management-unit",
                    "NodeType": "واحد",
                },
                {
                    "NodeKey": "vacant-manager-post",
                    "ParentKey": "employee-unit",
                    "NodeType": "پست",
                },
                {
                    "NodeKey": "employee-post",
                    "ParentKey": "vacant-manager-post",
                    "NodeType": "پست",
                },
                {
                    "NodeKey": "employee-occupant",
                    "ParentKey": "employee-post",
                    "NodeType": "متصدی",
                    "EmployeeCode": employee.employee_number,
                },
            ]
        )

        applied = sync_employee_organization(
            graph,
            self.company,
            {},
            {},
            complete_snapshot=True,
        )

        self.assertFalse(frappe.db.get_value("Employee", employee.name, "reports_to"))
        self.assertEqual(
            frappe.db.get_value("Employee", employee.name, "custom_rahkaran_interim_manager"),
            0,
        )
        self.assertEqual(applied["reports_to_updated"], 1)
        self.assertTrue(
            any(issue.get("field") == "reports_to" for issue in applied["issues"])
        )

    def test_reports_to_follows_unit_supervisors_across_branches_and_multiple_levels(self):
        def make_employee(code, name):
            return frappe.get_doc(
                {
                    "doctype": "Employee",
                    "first_name": name,
                    "employee_number": code,
                    "company": self.company,
                    "gender": self.gender,
                    "date_of_birth": "1990-01-01",
                    "date_of_joining": "2020-01-01",
                    "status": "Active",
                }
            ).insert(ignore_permissions=True)

        manager = make_employee(f"ORG-M1-{self.token}", "Manager One")
        middle_manager = make_employee(f"ORG-M2-{self.token}", "Manager Two")
        employee = make_employee(f"ORG-E-{self.token}", "Employee")
        graph = build_organization_graph(
            [
                {"NodeKey": "unit-top", "ParentKey": "", "NodeType": "واحد"},
                {
                    "NodeKey": "post-top-manager",
                    "ParentKey": "unit-top",
                    "NodeType": "پست",
                    "PostTitle": "کارشناس",
                },
                {
                    "NodeKey": "occupant-top-manager",
                    "ParentKey": "post-top-manager",
                    "NodeType": "متصدی",
                    "EmployeeCode": manager.employee_number,
                },
                {
                    "NodeKey": "unit-middle",
                    "ParentKey": "unit-top",
                    "NodeType": "واحد",
                },
                {
                    "NodeKey": "post-middle-manager",
                    "ParentKey": "unit-middle",
                    "NodeType": "پست",
                    "PostTitle": "کارمند",
                },
                {
                    "NodeKey": "occupant-middle-manager",
                    "ParentKey": "post-middle-manager",
                    "NodeType": "متصدی",
                    "EmployeeCode": middle_manager.employee_number,
                },
                {
                    "NodeKey": "unit-leaf",
                    "ParentKey": "unit-middle",
                    "NodeType": "واحد",
                },
                {
                    "NodeKey": "post-employee",
                    "ParentKey": "unit-leaf",
                    "NodeType": "پست",
                    "PostTitle": "مدیر ارشد",
                },
                {
                    "NodeKey": "occupant-employee",
                    "ParentKey": "post-employee",
                    "NodeType": "متصدی",
                    "EmployeeCode": employee.employee_number,
                },
            ]
        )

        applied = sync_employee_organization(
            graph,
            self.company,
            {},
            {},
            complete_snapshot=True,
        )

        self.assertEqual(applied["reports_to_updated"], 2)
        self.assertEqual(
            frappe.db.get_value("Employee", middle_manager.name, "reports_to"), manager.name
        )
        self.assertEqual(
            frappe.db.get_value("Employee", employee.name, "reports_to"), middle_manager.name
        )

        repeated = sync_employee_organization(
            graph,
            self.company,
            {},
            {},
            complete_snapshot=True,
        )
        self.assertEqual(repeated["reports_to_updated"], 0)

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
        self.assertGreaterEqual(dry_run["source_nodes_deactivated"], 1)
        self.assertEqual(frappe.db.get_value(DOCTYPE, occupant_name, "employee"), employee.name)
        self.assertEqual(frappe.db.get_value(DOCTYPE, occupant_name, "source_present"), 1)

        complete_result = persist_organization_graph(current_snapshot, complete_snapshot=True)
        self.assertGreaterEqual(complete_result["stale_employee_links_cleared"], 1)
        self.assertGreaterEqual(complete_result["source_nodes_deactivated"], 1)
        self.assertFalse(frappe.db.get_value(DOCTYPE, occupant_name, "employee"))
        self.assertEqual(frappe.db.get_value(DOCTYPE, occupant_name, "source_present"), 0)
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
        for fieldname in ("leave_approver", "expense_approver", "shift_request_approver"):
            self.assertEqual(
                frappe.db.get_value("Employee", employee.name, fieldname), manager_user.name
            )
        dept_a = frappe.get_doc("Department", standard["department_map"][f"unit-a-{self.token}"])
        dept_b = frappe.get_doc("Department", standard["department_map"][f"unit-b-{self.token}"])
        self.assertNotEqual(dept_a.name, dept_b.name)
        self.assertIn(f"unit-a-{self.token}", dept_a.department_name)
        self.assertIn(f"unit-b-{self.token}", dept_b.department_name)
        self.assertEqual(frappe.db.get_value("User", manager_user.name, "first_name"), user_before)
        manager_roles = set(
            frappe.get_all("Has Role", filters={"parent": manager_user.name}, pluck="role")
        )
        self.assertTrue(set(roles_before).issubset(manager_roles))
        self.assertTrue({"Leave Approver", "Expense Approver"}.issubset(manager_roles))
        for table in ("leave_approvers", "expense_approvers", "shift_request_approver"):
            self.assertEqual(dept_a.get(table)[0].approver, manager_user.name)
            self.assertTrue(dept_a.get(table)[0].custom_rahkaran_managed)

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
        self.assertEqual(reapplied["employee_approvers_updated"], 0)
        self.assertEqual(reapplied["department_approvers_updated"], 0)

        graph_without_manager = build_organization_graph(
            [
                row
                for row in graph["raw_rows"].values()
                if row.get("NodeKey") != f"occupant-manager-{self.token}"
            ]
        )
        incomplete = sync_employee_organization(
            graph_without_manager,
            self.company,
            repeated["department_map"],
            repeated["designation_map"],
            complete_snapshot=False,
        )
        self.assertEqual(incomplete["reports_to_updated"], 0)
        self.assertEqual(frappe.db.get_value("Employee", employee.name, "reports_to"), manager.name)
        frappe.db.set_value("Employee", employee.name, "custom_rahkaran_interim_manager", 1)

        manually_linked = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": "Manual Reporting Link",
                "employee_number": f"ORG-MANUAL-{self.token}",
                "company": self.company,
                "gender": self.gender,
                "date_of_birth": "1990-01-01",
                "date_of_joining": "2020-01-01",
                "status": "Active",
                "reports_to": manager.name,
                "custom_rahkaran_interim_manager": 0,
            }
        ).insert(ignore_permissions=True)
        incomplete_graph_rows = [row for row in graph["raw_rows"].values()]
        incomplete_graph_rows.append(
            {
                "NodeKey": f"manual-occupant-{self.token}",
                "ParentKey": f"employee-post-{self.token}",
                "NodeType": "متصدی",
                "EmployeeCode": manually_linked.employee_number,
            }
        )
        complete_graph = build_organization_graph(incomplete_graph_rows)
        complete = sync_employee_organization(
            complete_graph,
            self.company,
            repeated["department_map"],
            repeated["designation_map"],
            complete_snapshot=True,
        )
        self.assertEqual(complete["reports_to_updated"], 1)
        self.assertFalse(frappe.db.get_value("Employee", employee.name, "reports_to"))
        self.assertEqual(
            frappe.db.get_value("Employee", manually_linked.name, "reports_to"), manager.name
        )

    def test_hr_references_use_job_group_and_job_class_not_post_grade(self):
        manager_code = f"ORG-M-{self.token}"
        employee_code = f"ORG-E-{self.token}"

        def make_employee(code, name):
            return frappe.get_doc(
                {
                    "doctype": "Employee",
                    "first_name": name,
                    "employee_number": code,
                    "company": self.company,
                    "gender": self.gender,
                    "date_of_birth": "1990-01-01",
                    "date_of_joining": "2020-01-01",
                    "status": "Active",
                }
            ).insert(ignore_permissions=True)

        manager = make_employee(manager_code, "مدیر")
        employee = make_employee(employee_code, "کارمند")
        graph = build_organization_graph(
            [
                {
                    "NodeKey": f"unit-{self.token}",
                    "ParentKey": "",
                    "NodeType": "واحد",
                    "DepartmentCode": f"D-{self.token}",
                    "DepartmentTitle": f"واحد آزمون {self.token}",
                },
                {
                    "NodeKey": f"post-manager-{self.token}",
                    "ParentKey": f"unit-{self.token}",
                    "NodeType": "پست",
                    "PostCode": f"PM-{self.token}",
                    "PostTitle": "مدیر واحد",
                    "PostGrade": "Grade A",
                },
                {
                    "NodeKey": f"post-vacant-{self.token}",
                    "ParentKey": f"post-manager-{self.token}",
                    "NodeType": "پست",
                    "PostCode": f"PV-{self.token}",
                    "PostTitle": "پست خالی",
                },
                {
                    "NodeKey": f"post-employee-{self.token}",
                    "ParentKey": f"post-vacant-{self.token}",
                    "NodeType": "پست",
                    "PostCode": f"PE-{self.token}",
                    "PostTitle": "کارشناس واحد",
                    "PostGrade": "Grade B",
                },
                {
                    "NodeKey": f"occupant-manager-{self.token}",
                    "ParentKey": f"post-manager-{self.token}",
                    "NodeType": "متصدی",
                    "EmployeeCode": manager_code,
                    "EmployeeName": "مدیر آزمایشی",
                    "JobTitle": "مدیر",
                    "PostGrade": "Grade A",
                    "JobGroupCode": f"JG-{self.token}",
                    "JobGroupTitle": f"گروه شغلی {self.token}",
                    "JobClassTitle": f"رسته {self.token}",
                },
                {
                    "NodeKey": f"occupant-employee-{self.token}",
                    "ParentKey": f"post-employee-{self.token}",
                    "NodeType": "متصدی",
                    "EmployeeCode": employee_code,
                    "EmployeeName": "کارمند آزمایشی",
                    "JobTitle": "کارشناس",
                    "PostGrade": "Grade B",
                    "JobGroupCode": f"JG-{self.token}",
                    "JobGroupTitle": f"گروه شغلی {self.token}",
                    "JobClassTitle": f"رسته {self.token}",
                },
            ]
        )

        persist_organization_graph(graph)
        standard = sync_standard_departments_and_designations(graph, self.company)
        applied = sync_employee_organization(
            graph,
            self.company,
            standard["department_map"],
            standard["designation_map"],
            employee_grade_map=standard["employee_grade_map"],
            employee_group_map=standard["employee_group_map"],
            complete_snapshot=True,
        )
        self.assertEqual(standard["employee_grades_created"], 1)
        self.assertEqual(standard["employee_groups_created"], 1)
        self.assertEqual(applied["employee_grade_links_updated"], 2)
        self.assertEqual(applied["employee_group_members_added"], 2)
        post = frappe.get_doc(DOCTYPE, f"post-employee-{self.token}")
        self.assertEqual(post.node_title, "کارشناس واحد")
        self.assertEqual(post.post_code, f"PE-{self.token}")
        self.assertEqual(post.parent_node, f"post-vacant-{self.token}")
        self.assertEqual(
            frappe.db.get_value("Employee", employee.name, "grade"),
            f"گروه شغلی {self.token}",
        )
        # A structurally ancestral occupied Post remains a marked escalation.
        self.assertEqual(frappe.db.get_value("Employee", employee.name, "reports_to"), manager.name)
        self.assertEqual(applied["reports_to_updated"], 1)
        group_name = standard["employee_group_map"][f"رسته {self.token}"]
        members = frappe.get_all(
            "Employee Group Table",
            filters={"parent": group_name},
            pluck="employee",
        )
        self.assertCountEqual(members, [manager.name, employee.name])
        self.assertTrue(
            frappe.db.get_value(DOCTYPE, f"occupant-employee-{self.token}", "node_title")
        )

        repeated_standard = sync_standard_departments_and_designations(graph, self.company)
        repeated = sync_employee_organization(
            graph,
            self.company,
            repeated_standard["department_map"],
            repeated_standard["designation_map"],
            employee_grade_map=repeated_standard["employee_grade_map"],
            employee_group_map=repeated_standard["employee_group_map"],
            complete_snapshot=True,
        )
        self.assertEqual(repeated_standard["employee_grades_created"], 0)
        self.assertEqual(repeated_standard["employee_groups_created"], 0)
        self.assertEqual(repeated["employee_grade_links_updated"], 0)
        self.assertEqual(repeated["employee_group_members_added"], 0)

    def test_standard_cost_center_upsert_and_employee_payroll_assignment_are_idempotent(self):
        code = "9" + f"{uuid4().int % 10**11:011d}"
        cost_center_title = f"{code}-مرکز هزینه آزمایشی"
        employee = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": "Cost Center Employee",
                "employee_number": f"CC-{self.token}",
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
                    "NodeKey": f"cc-unit-{self.token}",
                    "ParentKey": "",
                    "NodeType": "واحد",
                    "DepartmentCode": f"D-{self.token}",
                    "DepartmentTitle": f"واحد مرکز هزینه {self.token}",
                },
                {
                    "NodeKey": f"cc-post-{self.token}",
                    "ParentKey": f"cc-unit-{self.token}",
                    "NodeType": "پست",
                    "PostTitle": "پست آزمایشی",
                },
                {
                    "NodeKey": f"cc-occupant-{self.token}",
                    "ParentKey": f"cc-post-{self.token}",
                    "NodeType": "متصدی",
                    "EmployeeCode": employee.employee_number,
                    "EmployeeName": employee.employee_name,
                    "CostCenterTitle": cost_center_title,
                },
            ]
        )

        standard = sync_standard_departments_and_designations(graph, self.company)
        self.assertEqual(standard["cost_centers_created"], 1)
        center = frappe.db.get_value(
            "Cost Center", {"custom_rahkaran_cost_center_id": code},
            ["name", "cost_center_name", "cost_center_number", "parent_cost_center", "is_group"],
            as_dict=True,
        )
        self.assertEqual(center.cost_center_number, code)
        self.assertEqual(center.cost_center_name, "مرکز هزینه آزمایشی")
        company_cost_center = frappe.get_doc(
            "Cost Center", frappe.db.get_value("Company", self.company, "cost_center")
        )
        expected_parent = (
            company_cost_center.name
            if company_cost_center.is_group
            else company_cost_center.parent_cost_center
        )
        self.assertEqual(center.parent_cost_center, expected_parent)
        self.assertTrue(frappe.db.get_value("Cost Center", expected_parent, "is_group"))
        self.assertFalse(center.is_group)

        applied = sync_employee_organization(
            graph,
            self.company,
            standard["department_map"],
            standard["designation_map"],
            cost_center_map=standard["cost_center_map"],
        )
        self.assertEqual(applied["employee_cost_center_links_updated"], 1)
        self.assertEqual(
            frappe.db.get_value("Employee", employee.name, "payroll_cost_center"), center.name
        )
        self.assertTrue(
            frappe.db.get_value(
                "Employee",
                employee.name,
                "custom_rahkaran_managed_payroll_cost_center",
            )
        )
        department = standard["department_map"][f"cc-unit-{self.token}"]
        self.assertEqual(
            frappe.db.get_value("Department", department, "payroll_cost_center"), center.name
        )
        self.assertTrue(
            frappe.db.get_value(
                "Department",
                department,
                "custom_rahkaran_managed_payroll_cost_center",
            )
        )

        repeated_standard = sync_standard_departments_and_designations(graph, self.company)
        repeated = sync_employee_organization(
            graph,
            self.company,
            repeated_standard["department_map"],
            repeated_standard["designation_map"],
            cost_center_map=repeated_standard["cost_center_map"],
        )
        self.assertEqual(repeated_standard["cost_centers_created"], 0)
        self.assertEqual(repeated_standard["cost_centers_updated"], 0)
        self.assertEqual(repeated["employee_cost_center_links_updated"], 0)
        self.assertEqual(repeated["department_cost_center_links_updated"], 0)

        changed_title = f"{code}-مرکز هزینه به‌روزشده"
        changed_graph = build_organization_graph(
            [
                {
                    "NodeKey": f"cc-unit-{self.token}",
                    "ParentKey": "",
                    "NodeType": "واحد",
                    "DepartmentCode": f"D-{self.token}",
                    "DepartmentTitle": f"واحد مرکز هزینه {self.token}",
                },
                {
                    "NodeKey": f"cc-post-{self.token}",
                    "ParentKey": f"cc-unit-{self.token}",
                    "NodeType": "پست",
                    "PostTitle": "پست آزمایشی",
                },
                {
                    "NodeKey": f"cc-occupant-{self.token}",
                    "ParentKey": f"cc-post-{self.token}",
                    "NodeType": "متصدی",
                    "EmployeeCode": employee.employee_number,
                    "EmployeeName": employee.employee_name,
                    "CostCenterTitle": changed_title,
                },
            ]
        )
        changed_standard = sync_standard_departments_and_designations(
            changed_graph, self.company
        )
        self.assertEqual(changed_standard["cost_centers_created"], 0)
        self.assertEqual(changed_standard["cost_centers_updated"], 1)
        changed = sync_employee_organization(
            changed_graph,
            self.company,
            changed_standard["department_map"],
            changed_standard["designation_map"],
            cost_center_map=changed_standard["cost_center_map"],
        )
        # A title change updates the referenced Cost Center in place; the
        # Employee link remains the same standard document and is not changed.
        self.assertEqual(changed["employee_cost_center_links_updated"], 0)
        self.assertEqual(
            frappe.db.get_value("Employee", employee.name, "payroll_cost_center"), center.name
        )
        self.assertEqual(
            frappe.db.get_value("Cost Center", center.name, "cost_center_name"),
            "مرکز هزینه به‌روزشده",
        )

        blank_cost_center_graph = build_organization_graph(
            [
                {
                    "NodeKey": f"cc-unit-{self.token}",
                    "ParentKey": "",
                    "NodeType": "واحد",
                    "DepartmentCode": f"D-{self.token}",
                    "DepartmentTitle": f"واحد مرکز هزینه {self.token}",
                },
                {
                    "NodeKey": f"cc-post-{self.token}",
                    "ParentKey": f"cc-unit-{self.token}",
                    "NodeType": "پست",
                    "PostTitle": "پست آزمایشی",
                },
                {
                    "NodeKey": f"cc-occupant-{self.token}",
                    "ParentKey": f"cc-post-{self.token}",
                    "NodeType": "متصدی",
                    "EmployeeCode": employee.employee_number,
                    "EmployeeName": employee.employee_name,
                    "CostCenterTitle": "",
                },
            ]
        )
        blank_standard = sync_standard_departments_and_designations(
            blank_cost_center_graph, self.company
        )
        cleared = sync_employee_organization(
            blank_cost_center_graph,
            self.company,
            blank_standard["department_map"],
            blank_standard["designation_map"],
            cost_center_map=blank_standard["cost_center_map"],
            complete_snapshot=True,
        )
        self.assertEqual(cleared["employee_cost_center_links_updated"], 1)
        self.assertFalse(
            frappe.db.get_value("Employee", employee.name, "payroll_cost_center")
        )
        self.assertFalse(frappe.db.get_value("Department", department, "payroll_cost_center"))

    def test_cost_center_title_parser_supports_composite_numeric_code(self):
        from frappe_rahkaran.sync.organization_persistence import _parse_cost_center_title

        self.assertEqual(
            _parse_cost_center_title("2021-08-مرکز هزینه آزمایشی", None),
            ("2021-08", "مرکز هزینه آزمایشی"),
        )

    def test_employment_type_reference_is_safe_and_idempotent(self):
        source_id = f"ET-{self.token}"
        title = f"Employment type {self.token}"
        rows = [
            {
                "employmentTypeId": source_id,
                "employmentTypeTitle": title,
                "employeeCode": f"E-{self.token}",
                "fullName": "کارمند آزمایشی",
            }
        ]
        planned = sync_employment_types(rows, dry_run=True)
        self.assertEqual(planned["employment_types_created"], 1)
        self.assertIn(title, planned["employment_type_names"])
        self.assertFalse(frappe.db.exists("Employment Type", title))

        created = sync_employment_types(rows)
        self.assertEqual(created["employment_types_created"], 1)
        self.assertEqual(
            frappe.db.get_value("Employment Type", title, "custom_rahkaran_employment_type_id"),
            source_id,
        )
        repeated = sync_employment_types(rows)
        self.assertEqual(repeated["employment_types_created"], 0)
        self.assertEqual(repeated["employment_types_updated"], 0)
        self.assertEqual(repeated["employment_types_unchanged"], 1)

    def test_group_membership_dry_run_counts_groups_created_in_same_sync(self):
        employee_code = f"GROUP-{self.token}"
        employee = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": "Group Test",
                "employee_number": employee_code,
                "company": self.company,
                "gender": self.gender,
                "date_of_birth": "1990-01-01",
                "date_of_joining": "2020-01-01",
                "status": "Active",
            }
        ).insert(ignore_permissions=True)
        title = f"رسته آزمون {self.token}"
        group_name = f"گروه آزمون {self.token}"

        result = _sync_employee_group_memberships(
            [
                {
                    "NodeType": "متصدی",
                    "EmployeeCode": employee_code,
                    "EmployeeName": employee.employee_name,
                    "JobClassTitle": title,
                }
            ],
            {employee_code: [employee]},
            {title: group_name},
            dry_run=True,
        )

        self.assertEqual(result["employee_group_members_added"], 1)
        self.assertEqual(result["employee_group_members_unchanged"], 0)
        self.assertFalse(frappe.db.exists("Employee Group", group_name))

        frappe.get_doc(
            {
                "doctype": "Employee Group",
                "employee_group_name": group_name,
                "custom_rahkaran_job_class_title": title,
            }
        ).insert(ignore_permissions=True)
        applied = _sync_employee_group_memberships(
            [
                {
                    "NodeType": "متصدی",
                    "EmployeeCode": employee_code,
                    "EmployeeName": employee.employee_name,
                    "JobClassTitle": title,
                }
            ],
            {employee_code: [employee]},
            {title: group_name},
        )
        self.assertEqual(applied["employee_group_members_added"], 1)
        group = frappe.get_doc("Employee Group", group_name)
        self.assertEqual(len(group.employee_list), 1)
        self.assertEqual(group.employee_list[0].employee, employee.name)
        self.assertTrue(group.employee_list[0].custom_rahkaran_managed)

        repeated = _sync_employee_group_memberships(
            [
                {
                    "NodeType": "متصدی",
                    "EmployeeCode": employee_code,
                    "EmployeeName": employee.employee_name,
                    "JobClassTitle": title,
                }
            ],
            {employee_code: [employee]},
            {title: group_name},
        )
        self.assertEqual(repeated["employee_group_members_added"], 0)
        self.assertEqual(repeated["employee_group_members_unchanged"], 1)

    def test_store_branch_requires_cost_center_and_real_unit_ancestor(self):
        employee_code = f"BRANCH-{self.token}"
        wrong_employee_code = f"BRANCH-WRONG-{self.token}"
        cost_center = f"CC-{self.token}"
        branch_name = f"فروشگاه آزمون {self.token}"
        department_code = f"UNIT-{self.token}"
        wrong_department_code = f"OTHER-UNIT-{self.token}"
        employee = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": "Branch Test",
                "employee_number": employee_code,
                "company": self.company,
                "gender": self.gender,
                "date_of_birth": "1990-01-01",
                "date_of_joining": "2020-01-01",
                "status": "Active",
            }
        ).insert(ignore_permissions=True)
        wrong_employee = frappe.get_doc(
            {
                "doctype": "Employee",
                "first_name": "Wrong Branch Test",
                "employee_number": wrong_employee_code,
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
                    "NodeKey": f"root-{self.token}",
                    "ParentKey": "",
                    "NodeType": "واحد",
                    "DepartmentTitle": f"ریشه {self.token}",
                },
                {
                    "NodeKey": f"unit-{self.token}",
                    "ParentKey": f"root-{self.token}",
                    "NodeType": "واحد",
                    "DepartmentCode": department_code,
                    "DepartmentTitle": f"واحد فروش {self.token}",
                },
                {
                    "NodeKey": f"wrong-unit-{self.token}",
                    "ParentKey": f"root-{self.token}",
                    "NodeType": "واحد",
                    "DepartmentCode": wrong_department_code,
                    "DepartmentTitle": f"واحد نامرتبط {self.token}",
                },
                {
                    "NodeKey": f"post-{self.token}",
                    "ParentKey": f"unit-{self.token}",
                    "NodeType": "پست",
                    "PostCode": f"POST-{self.token}",
                    "PostTitle": f"پست فروش {self.token}",
                },
                {
                    "NodeKey": f"occupant-{self.token}",
                    "ParentKey": f"post-{self.token}",
                    "NodeType": "متصدی",
                    "EmployeeCode": employee_code,
                    "EmployeeName": "کارمند آزمایشی",
                    "DepartmentCode": department_code,
                    "JobTitle": f"فروشنده {self.token}",
                    "CostCenterTitle": cost_center,
                },
                {
                    "NodeKey": f"wrong-post-{self.token}",
                    "ParentKey": f"wrong-unit-{self.token}",
                    "NodeType": "پست",
                    "PostCode": f"WRONG-POST-{self.token}",
                    "PostTitle": f"پست نامرتبط {self.token}",
                },
                {
                    "NodeKey": f"wrong-occupant-{self.token}",
                    "ParentKey": f"wrong-post-{self.token}",
                    "NodeType": "متصدی",
                    "EmployeeCode": wrong_employee_code,
                    "EmployeeName": "کارمند نامرتبط آزمایشی",
                    "DepartmentCode": wrong_department_code,
                    "JobTitle": f"فروشنده {self.token}",
                    "CostCenterTitle": cost_center,
                },
            ]
        )
        mapping = {
            cost_center: {
                "branch": branch_name,
                "ancestor_department_codes": [department_code],
            }
        }
        dry = _sync_branches(graph, mapping, dry_run=True)
        self.assertEqual(dry["branches_created"], 1)
        self.assertEqual(dry["branch_map"], {employee_code: branch_name})
        self.assertFalse(frappe.db.exists("Branch", branch_name))

        standard = sync_standard_departments_and_designations(
            graph, self.company, branch_cost_center_mapping=mapping
        )
        self.assertEqual(standard["branches_created"], 1)
        persisted = persist_organization_graph(graph)
        self.assertEqual(persisted["created"], graph["node_count"])
        persisted_post = frappe.get_doc(DOCTYPE, f"post-{self.token}")
        post_source = json.loads(persisted_post.source_data)
        self.assertEqual(post_source["PostCode"], f"POST-{self.token}")
        self.assertEqual(post_source["PostTitle"], f"پست فروش {self.token}")
        applied = sync_employee_organization(
            graph,
            self.company,
            standard["department_map"],
            standard["designation_map"],
            branch_map=standard["branch_map"],
        )
        self.assertEqual(applied["branch_links_updated"], 1)
        self.assertEqual(frappe.db.get_value("Employee", employee.name, "branch"), branch_name)
        self.assertFalse(frappe.db.get_value("Employee", wrong_employee.name, "branch"))

        wrong_path = {
            cost_center: {
                "branch": f"Wrong {branch_name}",
                "ancestor_department_codes": [f"OTHER-{self.token}"],
            }
        }
        rejected = _sync_branches(graph, wrong_path, dry_run=True)
        self.assertFalse(rejected["branch_map"])
        self.assertEqual(len(rejected["issues"]), 2)
        self.assertEqual(
            {issue["employee_code"] for issue in rejected["issues"]},
            {employee_code, wrong_employee_code},
        )
