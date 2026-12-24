"""Idempotent persistence for validated Rahkaran organization snapshots."""

import json
import re

import frappe
from frappe import _
from frappe.model.rename_doc import rename_doc as _rename_doc
from frappe.utils import now_datetime

from frappe_rahkaran.sync.organization import stale_employee_link_nodes

DOCTYPE = "Rahkaran Organization Node"


def persist_organization_graph(graph, dry_run=False, *, complete_snapshot=False):
    """Upsert every source node without interpreting its NodeType enumeration.

    The Frappe Tree parent link is set only when its referenced parent is present
    in this same validated snapshot. The exact upstream ParentKey is retained
    separately, including missing-parent references.
    """
    nodes = graph["nodes"]
    if not nodes:
        frappe.throw(_("The organization snapshot contains no nodes."))

    result = {
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "missing_parent_nodes": 0,
        "stale_employee_links_cleared": 0,
        "source_nodes_deactivated": 0,
    }
    ordered_keys = _source_hierarchy_order(nodes)
    source_order = {key: index for index, key in enumerate(ordered_keys, start=1)}
    stale_names = _stale_link_names(nodes, complete_snapshot=complete_snapshot)
    stale_source_names = _stale_source_names(nodes, complete_snapshot=complete_snapshot)
    if dry_run:
        for key in ordered_keys:
            result["updated" if frappe.db.exists(DOCTYPE, key) else "created"] += 1
        result["missing_parent_nodes"] = sum(
            1 for node in nodes.values() if node.get("ParentKey") and node["ParentKey"] not in nodes
        )
        result["stale_employee_links_cleared"] = len(stale_names)
        result["source_nodes_deactivated"] = len(stale_source_names)
        return result

    frappe.db.savepoint("rahkaran_organization_snapshot")
    try:
        # Mark source-absent nodes inactive before computing is_group so stale
        # children cannot leave an empty branch expandable after a full snapshot.
        for node_name in stale_source_names:
            frappe.db.set_value(
                DOCTYPE,
                node_name,
                {"source_present": 0, "employee": None},
                update_modified=False,
            )

        for key in ordered_keys:
            node = nodes[key]
            parent_key = node.get("ParentKey")
            parent_node = parent_key if parent_key in nodes else None
            payload = json.dumps(
                graph.get("raw_rows", {}).get(key, node),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            display_title = _node_text(node.get("NodeTitle"))
            if not display_title:
                display_title = {
                    "واحد": _node_text(node.get("DepartmentTitle")),
                    "پست": _node_text(node.get("PostTitle")),
                    "متصدی": _node_text(node.get("EmployeeName")),
                }.get(node.get("NodeType"), "")
            values = {
                "node_key": key,
                "parent_key": parent_key,
                "parent_node": parent_node,
                "node_type": _optional_text(node.get("NodeType")),
                "node_title": display_title or None,
                "department_code": (
                    _optional_text(node.get("DepartmentCode"))
                    if node.get("NodeType") == "واحد"
                    else None
                ),
                "post_code": (
                    _optional_text(node.get("PostCode")) if node.get("NodeType") == "پست" else None
                ),
                # Preserve this as text. It is the only permitted cross-report join key.
                "employee_code": _optional_text(node.get("EmployeeCode")),
                # Persist the source hierarchy's depth-first order independently of
                # Frappe's nested-set coordinates. Both tree and employee chart views
                # can then render source siblings consistently after every sync.
                "source_order": source_order[key],
                "source_present": 1,
                "is_group": int(
                    bool(graph["children"].get(key))
                    or bool(
                        frappe.db.exists(
                            DOCTYPE, {"parent_node": key, "source_present": 1}
                        )
                    )
                ),
                "source_data": payload,
            }
            if frappe.db.exists(DOCTYPE, key):
                doc = frappe.get_doc(DOCTYPE, key)
                if all(doc.get(field) == value for field, value in values.items()):
                    doc.db_set("last_seen_at", now_datetime(), update_modified=False)
                    result["unchanged"] += 1
                    continue
                doc.update(values)
                doc.last_seen_at = now_datetime()
                doc.save(ignore_permissions=True)
                result["updated"] += 1
            else:
                frappe.get_doc(
                    {"doctype": DOCTYPE, **values, "last_seen_at": now_datetime()}
                ).insert(ignore_permissions=True)
                result["created"] += 1

        result["missing_parent_nodes"] = sum(
            1 for node in nodes.values() if node.get("ParentKey") and node["ParentKey"] not in nodes
        )
        result["stale_employee_links_cleared"] = len(stale_names)
        result["source_nodes_deactivated"] = len(stale_source_names)
        return result
    except Exception:
        frappe.db.rollback(save_point="rahkaran_organization_snapshot")
        raise


def _stale_link_names(nodes, *, complete_snapshot):
    if complete_snapshot is not True or not nodes:
        return []
    existing = frappe.get_all(
        DOCTYPE,
        filters={"employee": ["is", "set"], "source_present": 1},
        fields=["name", "employee"],
        limit_page_length=50000,
    )
    return stale_employee_link_nodes(
        [(row.name, row.employee) for row in existing],
        nodes.keys(),
        complete_snapshot=True,
    )


def _stale_source_names(nodes, *, complete_snapshot):
    """Hide absent source nodes only after a complete snapshot has been attested."""
    if complete_snapshot is not True or not nodes:
        return []
    existing = frappe.get_all(
        DOCTYPE,
        filters={"source_present": 1},
        fields=["name", "node_key"],
        limit_page_length=50000,
    )
    current_keys = set(nodes)
    return sorted(row.name for row in existing if row.node_key not in current_keys)


def link_organization_employees(graph, dry_run=False):
    """Link occupant nodes only by exact textual EmployeeCode/employee_number."""
    result = {"linked": 0, "unmatched": 0, "ambiguous": 0, "cleared": 0}
    node_codes = {}
    for node in graph["nodes"].values():
        code = node.get("EmployeeCode")
        node_codes[node["NodeKey"]] = (
            code.strip() if isinstance(code, str) and code.strip() else None
        )

    employees_by_code = {}
    codes = sorted({code for code in node_codes.values() if code})
    if codes:
        for employee in frappe.get_all(
            "Employee",
            filters={"employee_number": ["in", codes]},
            fields=["name", "employee_number"],
            # The source report is capped at 20,000 rows. A larger result limit lets
            # duplicate employee numbers remain visible for ambiguity checks.
            limit_page_length=50000,
        ):
            employees_by_code.setdefault(employee.employee_number, []).append(employee.name)

    for node_name, code in node_codes.items():
        if not frappe.db.exists(DOCTYPE, node_name):
            result["unmatched"] += 1
            continue

        current_employee = frappe.db.get_value(DOCTYPE, node_name, "employee")
        employees = employees_by_code.get(code, []) if code else []
        if code and len(employees) > 1:
            result["ambiguous"] += 1
            new_employee = None
        elif code and not employees:
            result["unmatched"] += 1
            new_employee = None
        elif not code:
            new_employee = None
        else:
            new_employee = employees[0]

        if current_employee == new_employee:
            continue
        if not dry_run:
            frappe.db.set_value(DOCTYPE, node_name, "employee", new_employee, update_modified=False)
        if new_employee:
            result["linked"] += 1
        elif current_employee:
            result["cleared"] += 1

    return result


def sync_standard_departments_and_designations(
    graph,
    company,
    dry_run=False,
    *,
    branch_cost_center_mapping=None,
    cost_center_code_pattern=None,
):
    """Upsert standard HR records using only verified node kinds and source keys."""
    from collections import Counter

    from erpnext.setup.doctype.department.department import get_abbreviated_name
    from frappe.utils.nestedset import get_root_of

    result = {
        "departments_created": 0,
        "departments_updated": 0,
        "departments_unchanged": 0,
        "designations_created": 0,
        "designations_updated": 0,
        "designations_unchanged": 0,
        "department_map": {},
        "designation_map": {},
        "employee_grade_map": {},
        "employee_group_map": {},
        "employee_groups_created": 0,
        "employee_groups_updated": 0,
        "employee_group_members_added": 0,
        "employee_group_members_removed": 0,
        "employee_grades_created": 0,
        "employee_grades_updated": 0,
        "branches_created": 0,
        "branches_unchanged": 0,
        "branch_map": {},
        "cost_centers_created": 0,
        "cost_centers_updated": 0,
        "cost_centers_unchanged": 0,
        "cost_center_map": {},
        "issues": [],
    }
    if not company or not frappe.db.exists("Company", company):
        result["issues"].append(
            _issue("Department", "Company", "", "", "Company is missing or invalid.")
        )
        return result

    nodes = graph["nodes"]
    department_nodes = [node for node in nodes.values() if node.get("NodeType") == "واحد"]
    title_counts = Counter(
        _node_text(node.get("DepartmentTitle"))
        for node in department_nodes
        if _node_text(node.get("DepartmentTitle"))
    )
    unit_children = {node.get("ParentKey") for node in department_nodes if node.get("ParentKey")}
    root_name = get_root_of("Department")
    if not root_name:
        result["issues"].append(
            _issue(
                "Department",
                "parent_department",
                "",
                "",
                "The standard Department root does not exist.",
            )
        )
        return result

    department_field = "custom_rahkaran_department_id"
    if not frappe.get_meta("Department").has_field(department_field):
        result["issues"].append(
            _issue(
                "Department",
                department_field,
                "",
                "",
                "The Rahkaran Department identifier field is not installed.",
            )
        )
        return result

    department_by_node = {}
    for index, node_key in enumerate(_topological_order(nodes)):
        node = nodes[node_key]
        if node.get("NodeType") != "واحد":
            continue
        title = _node_text(node.get("DepartmentTitle"))
        if not title:
            result["issues"].append(
                _issue(
                    "Department",
                    "DepartmentTitle",
                    node_key,
                    _node_text(node.get("NodeTitle")),
                    "The source unit has no DepartmentTitle.",
                )
            )
            continue
        # ERPNext's standard Department autoname is title + company abbreviation.
        # Disambiguate repeated source titles by the stable NodeKey, never by title merging.
        display_title = f"{title} [{node_key}]" if title_counts[title] > 1 else title
        parent_key = node.get("ParentKey")
        if parent_key:
            parent_node = nodes.get(parent_key)
            if not parent_node or parent_node.get("NodeType") != "واحد":
                result["issues"].append(
                    _issue(
                        "Department",
                        "ParentKey",
                        node_key,
                        title,
                        "The unit parent does not resolve to a unit node.",
                    )
                )
                continue
            parent_name = department_by_node.get(parent_key)
            if not parent_name:
                result["issues"].append(
                    _issue(
                        "Department",
                        "ParentKey",
                        node_key,
                        title,
                        "The parent Department was not saved; this unit was skipped.",
                    )
                )
                continue
        else:
            parent_name = root_name

        try:
            matches = frappe.get_all(
                "Department", filters={department_field: node_key}, pluck="name", limit=2
            )
            if len(matches) > 1:
                raise ValueError(_("More than one Department uses this Rahkaran NodeKey."))
            name = matches[0] if matches else None
            if not name:
                matches = frappe.get_all(
                    "Department",
                    filters={"department_name": display_title, "company": company},
                    fields=["name", department_field],
                    limit=2,
                )
                if len(matches) > 1 or (matches and matches[0].get(department_field)):
                    raise ValueError(_("The Department title is already bound to another record."))
                name = matches[0].name if matches else None
            if not name:
                expected_name = get_abbreviated_name(display_title, company)
                if frappe.db.exists("Department", expected_name):
                    raise ValueError(_("The generated Department name is already in use."))
                name = None

            values = {
                "department_name": display_title,
                "company": company,
                "parent_department": parent_name,
                "is_group": int(node_key in unit_children),
                department_field: node_key,
            }
            if name:
                doc = frappe.get_doc("Department", name)
                changed = any(doc.get(field) != value for field, value in values.items())
                if changed:
                    if not dry_run:
                        frappe.db.savepoint(f"rahkaran_department_{index}")
                        try:
                            doc.update(values)
                            doc.save(ignore_permissions=True)
                        except Exception:
                            frappe.db.rollback(save_point=f"rahkaran_department_{index}")
                            raise
                    result["departments_updated"] += 1
                else:
                    result["departments_unchanged"] += 1
            else:
                if not dry_run:
                    frappe.db.savepoint(f"rahkaran_department_{index}")
                    try:
                        doc = frappe.get_doc({"doctype": "Department", **values})
                        doc.insert(ignore_permissions=True)
                        name = doc.name
                    except Exception:
                        frappe.db.rollback(save_point=f"rahkaran_department_{index}")
                        raise
                else:
                    name = get_abbreviated_name(display_title, company)
                result["departments_created"] += 1
            department_by_node[node_key] = name
        except Exception as exc:
            result["issues"].append(
                _issue(
                    "Department",
                    "NodeKey",
                    node_key,
                    title,
                    "ERPNext rejected the Department update.",
                    str(exc),
                )
            )

    # The report exposes JobTitle on occupant nodes. PostTitle/PostCode are kept in
    # the lossless Rahkaran tree and are deliberately not treated as Designation data.
    job_titles = sorted(
        {
            _node_text(node.get("JobTitle"))
            for node in nodes.values()
            if node.get("NodeType") == "متصدی" and _node_text(node.get("JobTitle"))
        }
    )
    for index, title in enumerate(job_titles):
        try:
            matches = frappe.get_all(
                "Designation", filters={"designation_name": title}, pluck="name", limit=2
            )
            if len(matches) > 1:
                raise ValueError(_("More than one Designation has the same source title."))
            if matches:
                result["designation_map"][title] = matches[0]
                result["designations_unchanged"] += 1
                continue
            if dry_run:
                result["designation_map"][title] = title
                result["designations_created"] += 1
                continue
            frappe.db.savepoint(f"rahkaran_designation_{index}")
            try:
                doc = frappe.get_doc({"doctype": "Designation", "designation_name": title})
                doc.insert(ignore_permissions=True)
            except Exception:
                frappe.db.rollback(save_point=f"rahkaran_designation_{index}")
                raise
            result["designation_map"][title] = doc.name
            result["designations_created"] += 1
        except Exception as exc:
            result["issues"].append(
                _issue(
                    "Designation",
                    "JobTitle",
                    "",
                    title,
                    "ERPNext rejected the Designation update.",
                    str(exc),
                )
            )

    result["department_map"] = department_by_node
    references = _sync_job_groups_and_employee_grades(graph, dry_run=dry_run)
    for key in (
        "employee_grade_map",
        "employee_group_map",
        "employee_groups_created",
        "employee_groups_updated",
        "employee_grades_created",
        "employee_grades_updated",
    ):
        result[key] = references[key]
    result["issues"].extend(references["issues"])
    branches = _sync_branches(graph, branch_cost_center_mapping or {}, dry_run=dry_run)
    result["branches_created"] = branches["branches_created"]
    result["branches_unchanged"] = branches["branches_unchanged"]
    result["branch_map"] = branches["branch_map"]
    result["issues"].extend(branches["issues"])
    cost_centers = _sync_cost_centers(
        graph,
        company,
        dry_run=dry_run,
        code_pattern=cost_center_code_pattern,
    )
    for key in (
        "cost_centers_created",
        "cost_centers_updated",
        "cost_centers_unchanged",
        "cost_center_map",
    ):
        result[key] = cost_centers[key]
    result["issues"].extend(cost_centers["issues"])
    return result


DEFAULT_COST_CENTER_CODE_PATTERN = (
    r"^(?P<code>[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)-(?P<name>.+)$"
)
RAHKARAN_COST_CENTER_ID_FIELD = "custom_rahkaran_cost_center_id"


def _parse_cost_center_title(value, pattern):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(_("Cost center title is empty."))
    match = re.fullmatch(pattern or DEFAULT_COST_CENTER_CODE_PATTERN, value.strip())
    if not match or not match.groupdict().get("code") or not match.groupdict().get("name"):
        raise ValueError(
            _("Cost center title does not match the configured code and name pattern.")
        )
    code = match.group("code").strip()
    name = match.group("name").strip()
    if not code or not name:
        raise ValueError(_("Cost center code and name are both required."))
    return code, name


def _sync_cost_centers(graph, company, *, dry_run=False, code_pattern=None):
    """Upsert cost centers without inferring any financial parent hierarchy."""
    result = {
        "cost_centers_created": 0,
        "cost_centers_updated": 0,
        "cost_centers_unchanged": 0,
        "cost_center_map": {},
        "issues": [],
    }
    pattern = (code_pattern or DEFAULT_COST_CENTER_CODE_PATTERN).strip()
    try:
        compiled = re.compile(pattern)
        if "code" not in compiled.groupindex or "name" not in compiled.groupindex:
            raise ValueError(_("The pattern must define named code and name groups."))
    except (re.error, ValueError) as exc:
        result["issues"].append(
            _issue("Organization Report", "cost_center_code_pattern", "", pattern,
                   "The configured Cost Center code pattern is invalid.", str(exc))
        )
        return result

    if not frappe.db.exists("Company", company):
        result["issues"].append(
            _issue("Cost Center", "company", "", company,
                   "The configured Company does not exist.")
        )
        return result
    company_root = frappe.db.get_value("Company", company, "cost_center")
    if not company_root or not frappe.db.exists("Cost Center", company_root):
        result["issues"].append(
            _issue("Cost Center", "parent_cost_center", "", company,
                   "The Company root Cost Center is missing.")
        )
        return result
    company_root_doc = frappe.db.get_value(
        "Cost Center",
        company_root,
        ["company", "parent_cost_center", "is_group"],
        as_dict=True,
    )
    if company_root_doc and company_root_doc.company == company and company_root_doc.is_group:
        parent_cost_center = company_root
    else:
        parent_cost_center = None
        current_parent = company_root_doc.parent_cost_center if company_root_doc else None
        if current_parent:
            parent_doc = frappe.db.get_value(
                "Cost Center", current_parent, ["company", "is_group"], as_dict=True
            )
            if parent_doc and parent_doc.company == company and parent_doc.is_group:
                parent_cost_center = current_parent
        if not parent_cost_center:
            company_group_roots = frappe.get_all(
                "Cost Center",
                filters={
                    "company": company,
                    "is_group": 1,
                    "parent_cost_center": ["is", "not set"],
                },
                pluck="name",
                limit=2,
            )
            if len(company_group_roots) == 1:
                parent_cost_center = company_group_roots[0]
        if not parent_cost_center:
            result["issues"].append(
                _issue(
                    "Cost Center",
                    "parent_cost_center",
                    "",
                    company,
                    "No unique existing Company Cost Center group can safely contain "
                    "Rahkaran Cost Centers.",
                )
            )
            return result
    meta = frappe.get_meta("Cost Center")
    if not meta.has_field(RAHKARAN_COST_CENTER_ID_FIELD):
        result["issues"].append(
            _issue("Cost Center", RAHKARAN_COST_CENTER_ID_FIELD, "", "",
                   "Rahkaran Cost Center identifier field is not installed.")
        )
        return result

    source_titles = sorted({
        _node_text(node.get("CostCenterTitle"))
        for node in graph["nodes"].values()
        if node.get("NodeType") == "متصدی" and _node_text(node.get("CostCenterTitle"))
    })
    parsed = {}
    code_sources = {}
    for title in source_titles:
        try:
            code, name = _parse_cost_center_title(title, pattern)
        except Exception as exc:
            result["issues"].append(
                _issue("Cost Center", "CostCenterTitle", "", title,
                       "The source Cost Center could not be parsed.", str(exc))
            )
            continue
        code_sources.setdefault(code, set()).add(title)
        parsed[title] = (code, name)

    conflicts = {code for code, titles in code_sources.items() if len(titles) > 1}
    for code in conflicts:
        titles = sorted(code_sources[code])
        for title in titles:
            result["issues"].append(
                _issue("Cost Center", "cost_center_number", "", title,
                       "Different source titles resolve to the same Cost Center number.", code)
            )
            parsed.pop(title, None)

    for index, (title, (code, name)) in enumerate(sorted(parsed.items())):
        try:
            matches = frappe.get_all(
                "Cost Center",
                filters={RAHKARAN_COST_CENTER_ID_FIELD: code, "company": company},
                fields=[
                    "name",
                    "cost_center_name",
                    "cost_center_number",
                    "parent_cost_center",
                    "is_group",
                ],
                limit=2,
            )
            if len(matches) > 1:
                raise ValueError(_("More than one Cost Center uses this Rahkaran code."))
            existing = matches[0] if matches else None
            if not existing:
                number_matches = frappe.get_all(
                    "Cost Center",
                    filters={"cost_center_number": code, "company": company},
                    fields=["name", "cost_center_name", RAHKARAN_COST_CENTER_ID_FIELD],
                    limit=2,
                )
                if len(number_matches) > 1:
                    raise ValueError(_("The Cost Center number is already ambiguous."))
                if number_matches:
                    match = number_matches[0]
                    if match.cost_center_name != name or match.get(RAHKARAN_COST_CENTER_ID_FIELD):
                        raise ValueError(
                            _("The Cost Center number is already bound to another record.")
                        )
                    existing = match

            if existing:
                changed = {}
                if existing.cost_center_name != name:
                    changed["cost_center_name"] = name
                if not frappe.db.get_value(
                    "Cost Center", existing.name, RAHKARAN_COST_CENTER_ID_FIELD
                ):
                    changed[RAHKARAN_COST_CENTER_ID_FIELD] = code
                if changed and not dry_run:
                    frappe.db.savepoint(f"rahkaran_cost_center_{index}")
                    try:
                        frappe.db.set_value(
                            "Cost Center", existing.name, changed, update_modified=True
                        )
                    except Exception:
                        frappe.db.rollback(save_point=f"rahkaran_cost_center_{index}")
                        raise
                result["cost_centers_updated" if changed else "cost_centers_unchanged"] += 1
                result["cost_center_map"][title] = existing.name
                continue

            if dry_run:
                result["cost_center_map"][title] = f"{code} - {name} - {company}"
            else:
                frappe.db.savepoint(f"rahkaran_cost_center_{index}")
                try:
                    doc = frappe.get_doc({
                        "doctype": "Cost Center",
                        "cost_center_name": name,
                        "cost_center_number": code,
                        "parent_cost_center": parent_cost_center,
                        "company": company,
                        "is_group": 0,
                        RAHKARAN_COST_CENTER_ID_FIELD: code,
                    })
                    doc.insert(ignore_permissions=True)
                    result["cost_center_map"][title] = doc.name
                except Exception:
                    frappe.db.rollback(save_point=f"rahkaran_cost_center_{index}")
                    raise
            result["cost_centers_created"] += 1
        except Exception as exc:
            result["issues"].append(
                _issue("Cost Center", "CostCenterTitle", "", title,
                       "ERPNext rejected the Cost Center update.", str(exc))
            )
    return result


def _sync_job_groups_and_employee_grades(graph, *, dry_run=False):
    """Upsert Employee Grade from JobGroup and Employee Group from JobClass."""
    from collections import defaultdict

    occupants = [node for node in graph["nodes"].values() if node.get("NodeType") == "متصدی"]
    result = {
        "employee_grade_map": {},
        "employee_group_map": {},
        "employee_groups_created": 0,
        "employee_groups_updated": 0,
        "employee_grades_created": 0,
        "employee_grades_updated": 0,
        "issues": [],
    }

    grades = defaultdict(set)
    grade_examples = {}
    groups = set()
    group_examples = {}
    for node in occupants:
        employee_code = _node_text(node.get("EmployeeCode"))
        employee_name = _node_text(node.get("EmployeeName"))
        code = _source_label(node.get("JobGroupCode"))
        title = _node_text(node.get("JobGroupTitle"))
        if code or title:
            if not code or not title:
                result["issues"].append(
                    _issue(
                        "Employee Grade",
                        "JobGroupCode/JobGroupTitle",
                        code or title,
                        employee_name,
                        "Job group requires both a textual code and title.",
                        personnel_code=employee_code,
                    )
                )
            else:
                grades[code].add(title)
                grade_examples.setdefault(code, (employee_code, employee_name))

        group_title = _node_text(node.get("JobClassTitle"))
        if group_title:
            groups.add(group_title)
            group_examples.setdefault(group_title, (employee_code, employee_name))

    grade_field = "custom_rahkaran_job_group_code"
    if not frappe.get_meta("Employee Grade").has_field(grade_field):
        if grades:
            result["issues"].append(
                _issue(
                    "Employee Grade",
                    grade_field,
                    "",
                    "",
                    "The Rahkaran JobGroup identifier field is not installed on Employee Grade.",
                )
            )
    else:
        for index, (code, titles) in enumerate(sorted(grades.items())):
            example_code, example_name = grade_examples[code]
            if len(titles) != 1:
                result["issues"].append(
                    _issue(
                        "Employee Grade",
                        "JobGroupTitle",
                        code,
                        example_name,
                        "One JobGroupCode maps to conflicting JobGroupTitle values.",
                        personnel_code=example_code,
                    )
                )
                continue
            title = next(iter(titles))
            if len(title) > 140:
                result["issues"].append(
                    _issue(
                        "Employee Grade",
                        "JobGroupTitle",
                        code,
                        example_name,
                        "JobGroupTitle exceeds the standard Employee Grade name limit.",
                        personnel_code=example_code,
                    )
                )
                continue
            try:
                matches = frappe.get_all(
                    "Employee Grade", filters={grade_field: code}, pluck="name", limit=2
                )
                if len(matches) > 1:
                    raise ValueError(_("More than one Employee Grade uses this JobGroupCode."))
                name = matches[0] if matches else None
                if not name and frappe.db.exists("Employee Grade", title):
                    existing_code = frappe.db.get_value("Employee Grade", title, grade_field)
                    if existing_code and existing_code != code:
                        raise ValueError(
                            _("The Employee Grade title is bound to another JobGroupCode.")
                        )
                    name = title
                if name:
                    doc = frappe.get_doc("Employee Grade", name)
                    changed = doc.name != title or doc.get(grade_field) != code
                    if changed and not dry_run:
                        savepoint = f"rahkaran_employee_grade_{index}"
                        frappe.db.savepoint(savepoint)
                        try:
                            if doc.name != title:
                                if frappe.db.exists("Employee Grade", title):
                                    raise ValueError(
                                        _("The target Employee Grade name already exists.")
                                    )
                                new_name = _rename_doc(
                                    "Employee Grade",
                                    doc.name,
                                    title,
                                    force=True,
                                    ignore_permissions=True,
                                )
                                doc = frappe.get_doc("Employee Grade", new_name)
                            doc.set(grade_field, code)
                            doc.save(ignore_permissions=True)
                        except Exception:
                            frappe.db.rollback(save_point=savepoint)
                            raise
                    result["employee_grade_map"][code] = (
                        title if dry_run else (title if changed else name)
                    )
                    if changed:
                        result["employee_grades_updated"] += 1
                else:
                    if not dry_run:
                        savepoint = f"rahkaran_employee_grade_{index}"
                        frappe.db.savepoint(savepoint)
                        try:
                            frappe.get_doc(
                                {
                                    "doctype": "Employee Grade",
                                    "name": title,
                                    grade_field: code,
                                }
                            ).insert(ignore_permissions=True)
                        except Exception:
                            frappe.db.rollback(save_point=savepoint)
                            raise
                    result["employee_grade_map"][code] = title
                    result["employee_grades_created"] += 1
            except Exception as exc:
                result["issues"].append(
                    _issue(
                        "Employee Grade",
                        "JobGroupCode/JobGroupTitle",
                        code,
                        example_name,
                        "ERPNext rejected the Employee Grade update.",
                        str(exc),
                        personnel_code=example_code,
                    )
                )

    group_field = "custom_rahkaran_job_class_title"
    if not frappe.get_meta("Employee Group").has_field(group_field):
        if groups:
            result["issues"].append(
                _issue(
                    "Employee Group",
                    group_field,
                    "",
                    "",
                    "The Rahkaran occupational category field is not installed on Employee Group.",
                )
            )
    else:
        for index, title in enumerate(sorted(groups)):
            example_code, example_name = group_examples[title]
            if len(title) > 140:
                result["issues"].append(
                    _issue(
                        "Employee Group",
                        "JobClassTitle",
                        title,
                        example_name,
                        "JobClassTitle exceeds the standard Employee Group name limit.",
                        personnel_code=example_code,
                    )
                )
                continue
            try:
                matches = frappe.get_all(
                    "Employee Group", filters={group_field: title}, pluck="name", limit=2
                )
                if len(matches) > 1:
                    raise ValueError(_("More than one Employee Group uses this JobClassTitle."))
                name = matches[0] if matches else None
                if not name:
                    name = frappe.db.get_value(
                        "Employee Group", {"employee_group_name": title}, "name"
                    )
                if name:
                    doc = frappe.get_doc("Employee Group", name)
                    existing_source = doc.get(group_field)
                    if existing_source and existing_source != title:
                        raise ValueError(
                            _("The Employee Group is bound to another source category.")
                        )
                    changed = not existing_source
                    if changed and not dry_run:
                        savepoint = f"rahkaran_employee_group_{index}"
                        frappe.db.savepoint(savepoint)
                        try:
                            doc.set(group_field, title)
                            doc.save(ignore_permissions=True)
                        except Exception:
                            frappe.db.rollback(save_point=savepoint)
                            raise
                    result["employee_group_map"][title] = name
                    if changed:
                        result["employee_groups_updated"] += 1
                else:
                    if not dry_run:
                        savepoint = f"rahkaran_employee_group_{index}"
                        frappe.db.savepoint(savepoint)
                        try:
                            doc = frappe.get_doc(
                                {
                                    "doctype": "Employee Group",
                                    "employee_group_name": title,
                                    group_field: title,
                                }
                            ).insert(ignore_permissions=True)
                            name = doc.name
                        except Exception:
                            frappe.db.rollback(save_point=savepoint)
                            raise
                    else:
                        name = title
                    result["employee_group_map"][title] = name
                    result["employee_groups_created"] += 1
            except Exception as exc:
                result["issues"].append(
                    _issue(
                        "Employee Group",
                        "JobClassTitle",
                        title,
                        example_name,
                        "ERPNext rejected the Employee Group update.",
                        str(exc),
                        personnel_code=example_code,
                    )
                )
    return result


def _sync_branches(graph, mapping, *, dry_run=False):
    """Create configured retail Branch records and resolve each occupant by its path."""
    result = {"branches_created": 0, "branches_unchanged": 0, "branch_map": {}, "issues": []}
    if not mapping:
        return result
    nodes = graph["nodes"]
    eligible = {}
    employee_candidates = {}
    blocked_employees = set()
    for node in nodes.values():
        if node.get("NodeType") != "متصدی":
            continue
        cost_center = _node_text(node.get("CostCenterTitle"))
        config = mapping.get(cost_center)
        if not config:
            continue
        employee_code = _node_text(node.get("EmployeeCode"))
        employee_name = _node_text(node.get("EmployeeName"))
        if not employee_code:
            result["issues"].append(
                _issue(
                    "Branch",
                    "EmployeeCode",
                    cost_center,
                    employee_name,
                    "A mapped store cost center cannot be assigned without a textual EmployeeCode.",
                )
            )
            continue
        branch = _node_text(config.get("branch")) if isinstance(config, dict) else ""
        required_codes = (
            config.get("ancestor_department_codes") if isinstance(config, dict) else None
        )
        if not branch or not isinstance(required_codes, list) or not required_codes:
            blocked_employees.add(employee_code)
            result["issues"].append(
                _issue(
                    "Branch",
                    "branch_cost_center_mapping",
                    cost_center,
                    employee_name,
                    "Store mapping must include a Branch and at least one allowed ancestor "
                    "DepartmentCode.",
                    personnel_code=employee_code,
                )
            )
            continue
        ancestor_codes = set()
        parent = node.get("ParentKey")
        seen = set()
        while parent and parent in nodes and parent not in seen:
            seen.add(parent)
            ancestor = nodes[parent]
            if ancestor.get("NodeType") == "واحد":
                code = _source_label(ancestor.get("DepartmentCode"))
                if code:
                    ancestor_codes.add(code)
            parent = ancestor.get("ParentKey")
        if not ancestor_codes.intersection({str(code).strip() for code in required_codes}):
            blocked_employees.add(employee_code)
            result["issues"].append(
                _issue(
                    "Branch",
                    "CostCenterTitle/DepartmentCode",
                    cost_center,
                    employee_name,
                    "CostCenterTitle maps to a store, but the employee's unit ancestors do not "
                    "match the configured store hierarchy.",
                    personnel_code=employee_code,
                )
            )
            continue
        eligible.setdefault(cost_center, set()).add(branch)
        employee_candidates.setdefault(employee_code, set()).add(branch)

    requested_branches = {branch for values in eligible.values() for branch in values}
    for cost_center, names in eligible.items():
        if len(names) != 1:
            result["issues"].append(
                _issue(
                    "Branch",
                    "CostCenterTitle",
                    cost_center,
                    "",
                    "One cost center maps to conflicting Branch records.",
                )
            )
            for node in nodes.values():
                if (
                    node.get("NodeType") == "متصدی"
                    and _node_text(node.get("CostCenterTitle")) == cost_center
                ):
                    code = _node_text(node.get("EmployeeCode"))
                    if code:
                        blocked_employees.add(code)

    if requested_branches and not frappe.db.exists("DocType", "Branch"):
        result["issues"].append(
            _issue(
                "Branch", "Branch", "", "", "The standard ERPNext Branch DocType is unavailable."
            )
        )
        return result
    for index, branch in enumerate(sorted(requested_branches)):
        try:
            if frappe.db.exists("Branch", branch):
                result["branches_unchanged"] += 1
            elif dry_run:
                result["branches_created"] += 1
            else:
                savepoint = f"rahkaran_branch_{index}"
                frappe.db.savepoint(savepoint)
                try:
                    frappe.get_doc({"doctype": "Branch", "branch": branch}).insert(
                        ignore_permissions=True
                    )
                except Exception:
                    frappe.db.rollback(save_point=savepoint)
                    raise
                result["branches_created"] += 1
        except Exception as exc:
            result["issues"].append(
                _issue(
                    "Branch", "branch", branch, "", "ERPNext rejected the Branch update.", str(exc)
                )
            )
    for cost_center, names in eligible.items():
        if len(names) == 1:
            branch = next(iter(names))
            if frappe.db.exists("Branch", branch) or dry_run:
                for employee_code, candidates in employee_candidates.items():
                    if branch in candidates and employee_code not in blocked_employees:
                        if len(candidates) == 1:
                            result["branch_map"][employee_code] = branch
                        else:
                            blocked_employees.add(employee_code)
                            result["branch_map"].pop(employee_code, None)
                            result["issues"].append(
                                _issue(
                                    "Branch",
                                    "CostCenterTitle",
                                    cost_center,
                                    "",
                                    "The employee has source posts in more than one configured "
                                    "store.",
                                    personnel_code=employee_code,
                                )
                            )
    return result


def _source_label(value):
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def sync_employment_types(
    rows,
    dry_run=False,
    *,
    id_field="employmentTypeId",
    title_field="employmentTypeTitle",
    employee_code_field="employeeCode",
    employee_name_field="fullName",
):
    """Upsert standard Employment Type records from configurable report fields."""
    from collections import defaultdict

    result = {
        "employment_types_created": 0,
        "employment_types_updated": 0,
        "employment_types_unchanged": 0,
        "employment_type_names": set(),
        "issues": [],
    }
    by_id = defaultdict(set)
    by_title = defaultdict(set)
    examples = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        external_id = _source_label(row.get(id_field))
        title = _node_text(row.get(title_field))
        if not external_id and not title:
            continue
        code = _node_text(row.get(employee_code_field))
        name = _node_text(row.get(employee_name_field))
        examples.setdefault((external_id, title), (code, name))
        if external_id and title:
            by_id[external_id].add(title)
            by_title[title].add(external_id)
        else:
            result["issues"].append(
                {
                    "field": f"{id_field}/{title_field}",
                    "source_value": external_id or title,
                    "employee_code": code,
                    "employee_name": name,
                    "reason": _("Employment type requires both a source identifier and a title."),
                }
            )

    if not frappe.get_meta("Employment Type").has_field("custom_rahkaran_employment_type_id"):
        if by_id:
            result["issues"].append(
                {
                    "field": "custom_rahkaran_employment_type_id",
                    "source_value": "",
                    "employee_code": "",
                    "employee_name": "",
                    "reason": _("The Rahkaran Employment Type identifier field is not installed."),
                }
            )
        return result

    for index, (external_id, titles) in enumerate(sorted(by_id.items())):
        first_title = next(iter(titles))
        code, name = examples[(external_id, first_title)]
        if len(titles) != 1 or len(by_title[first_title]) > 1:
            result["issues"].append(
                {
                    "field": title_field if len(titles) != 1 else id_field,
                    "source_value": external_id,
                    "employee_code": code,
                    "employee_name": name,
                    "reason": _("Employment type identifiers and titles do not map one-to-one."),
                }
            )
            continue
        if len(first_title) > 140:
            result["issues"].append(
                {
                    "field": title_field,
                    "source_value": external_id,
                    "employee_code": code,
                    "employee_name": name,
                    "reason": _("The employment type title exceeds the standard name limit."),
                }
            )
            continue
        try:
            matches = frappe.get_all(
                "Employment Type",
                filters={"custom_rahkaran_employment_type_id": external_id},
                fields=["name", "employee_type_name"],
                limit=2,
            )
            if len(matches) > 1:
                raise ValueError(_("More than one Employment Type uses this source identifier."))
            name_by_id = matches[0].name if matches else None
            exact = frappe.db.get_value(
                "Employment Type", {"employee_type_name": first_title}, "name"
            )
            if exact and exact != name_by_id:
                exact_id = frappe.db.get_value(
                    "Employment Type", exact, "custom_rahkaran_employment_type_id"
                )
                if exact_id and exact_id != external_id:
                    raise ValueError(
                        _("The Employment Type title is bound to another source identifier.")
                    )
                if not name_by_id:
                    name_by_id = exact
            changed = False
            if name_by_id:
                doc = frappe.get_doc("Employment Type", name_by_id)
                changed = (
                    doc.employee_type_name != first_title
                    or doc.custom_rahkaran_employment_type_id != external_id
                )
                if changed and not dry_run:
                    savepoint = f"rahkaran_employment_type_{index}"
                    frappe.db.savepoint(savepoint)
                    try:
                        if doc.employee_type_name != first_title:
                            if frappe.db.exists("Employment Type", first_title):
                                raise ValueError(
                                    _("The target Employment Type name already exists.")
                                )
                            new_name = _rename_doc(
                                "Employment Type",
                                doc.name,
                                first_title,
                                force=True,
                                ignore_permissions=True,
                            )
                            doc = frappe.get_doc("Employment Type", new_name)
                        doc.employee_type_name = first_title
                        doc.custom_rahkaran_employment_type_id = external_id
                        doc.save(ignore_permissions=True)
                    except Exception:
                        frappe.db.rollback(save_point=savepoint)
                        raise
                result["employment_type_names"].add(first_title if dry_run else doc.name)
                result["employment_types_updated" if changed else "employment_types_unchanged"] += 1
            else:
                if not dry_run:
                    savepoint = f"rahkaran_employment_type_{index}"
                    frappe.db.savepoint(savepoint)
                    try:
                        doc = frappe.get_doc(
                            {
                                "doctype": "Employment Type",
                                "employee_type_name": first_title,
                                "custom_rahkaran_employment_type_id": external_id,
                            }
                        ).insert(ignore_permissions=True)
                    except Exception:
                        frappe.db.rollback(save_point=savepoint)
                        raise
                    result["employment_type_names"].add(doc.name)
                else:
                    result["employment_type_names"].add(first_title)
                result["employment_types_created"] += 1
        except Exception as exc:
            result["issues"].append(
                {
                    "field": f"{id_field}/{title_field}",
                    "source_value": external_id,
                    "employee_code": code,
                    "employee_name": name,
                    "reason": _("ERPNext rejected the Employment Type update."),
                    "detail": str(exc),
                }
            )
    return result


def sync_employee_organization(
    graph,
    company,
    department_map,
    designation_map,
    dry_run=False,
    *,
    employee_grade_map=None,
    employee_group_map=None,
    branch_map=None,
    cost_center_map=None,
    complete_snapshot=False,
):
    """Update existing Employees' HR references from validated source rows."""
    employee_grade_map = employee_grade_map or {}
    employee_group_map = employee_group_map or {}
    branch_map = branch_map or {}
    cost_center_map = cost_center_map or {}
    result = {
        "department_links_updated": 0,
        "designation_links_updated": 0,
        "branch_links_updated": 0,
        "employee_grade_links_updated": 0,
        "employee_group_members_added": 0,
        "employee_group_members_removed": 0,
        "employee_group_members_unchanged": 0,
        "reports_to_updated": 0,
        "reports_to_unresolved": 0,
        "employee_cost_center_links_updated": 0,
        "department_cost_center_links_updated": 0,
        "employee_approvers_updated": 0,
        "department_approvers_updated": 0,
        "approver_roles_added": 0,
        "approver_roles_removed": 0,
        "employees_organization_unchanged": 0,
        "employees_organization_skipped": 0,
        "issues": [],
    }
    nodes = graph["nodes"]
    occupants = [node for node in nodes.values() if node.get("NodeType") == "متصدی"]
    codes = {
        code.strip()
        for node in occupants
        if isinstance((code := node.get("EmployeeCode")), str) and code.strip()
    }
    employees_by_code = {}
    if codes:
        for employee in frappe.get_all(
            "Employee",
            filters={"company": company, "employee_number": ["in", sorted(codes)]},
            fields=[
                "name",
                "employee_number",
                "status",
                "department",
                "designation",
                "branch",
                "grade",
                "reports_to",
                "employee_name",
                "department",
                "payroll_cost_center",
                "custom_rahkaran_managed_payroll_cost_center",
                "custom_rahkaran_interim_manager",
                "leave_approver",
                "expense_approver",
                "shift_request_approver",
                "user_id",
            ],
            limit_page_length=50000,
        ):
            employees_by_code.setdefault(employee.employee_number, []).append(employee)
    source_employee_names = {
        employee.name for matches in employees_by_code.values() for employee in matches
    }

    occupants_by_post = {}
    for node in occupants:
        occupants_by_post.setdefault(node.get("ParentKey"), []).append(node)
    direct_posts_by_unit = {}
    posts_by_unit = {}
    for node in nodes.values():
        if node.get("NodeType") == "پست":
            parent = nodes.get(node.get("ParentKey"))
            if parent and parent.get("NodeType") == "واحد":
                direct_posts_by_unit.setdefault(parent["NodeKey"], []).append(node["NodeKey"])
            unit_key = _nearest_unit_key(node, nodes)
            if unit_key:
                posts_by_unit.setdefault(unit_key, []).append(node["NodeKey"])
    candidates_by_code = {}
    for node in occupants:
        code = node.get("EmployeeCode")
        row_name = _node_text(node.get("EmployeeName"))
        if not isinstance(code, str) or not code.strip():
            result["employees_organization_skipped"] += 1
            result["issues"].append(
                _issue(
                    "Employee",
                    "EmployeeCode",
                    "",
                    row_name,
                    "The occupant has no textual EmployeeCode.",
                )
            )
            continue
        code = code.strip()
        matches = employees_by_code.get(code, [])
        if len(matches) != 1:
            result["employees_organization_skipped"] += 1
            result["issues"].append(
                _issue(
                    "Employee",
                    "employee_number",
                    code,
                    row_name,
                    "No matching Employee exists in the configured Company."
                    if not matches
                    else "EmployeeCode matches multiple Employees in the configured Company.",
                )
            )
            continue
        employee = matches[0]
        # Preserve the last HR assignment for an exited employee.
        if employee.get("status") in {"Inactive", "Left", "Suspended"}:
            result["employees_organization_skipped"] += 1
            continue
        if not row_name:
            row_name = employee.employee_name

        candidate = {
            "department": None,
            "designation": None,
            "branch": None,
            "grade": None,
            "reports_to": None,
            "custom_rahkaran_interim_manager": None,
            "payroll_cost_center": None,
        }
        parent_key = node.get("ParentKey")
        post = nodes.get(parent_key)
        department_node = None
        if not post or post.get("NodeType") != "پست":
            result["employees_organization_skipped"] += 1
            result["issues"].append(
                _issue(
                    "Employee",
                    "ParentKey",
                    code,
                    row_name,
                    "The occupant is not linked to a valid post node.",
                )
            )
        else:
            seen = set()
            current = post
            while current:
                key = current.get("NodeKey")
                if key in seen:
                    break
                seen.add(key)
                if current.get("NodeType") == "واحد":
                    department_node = current
                    break
                current = nodes.get(current.get("ParentKey")) if current.get("ParentKey") else None
            if not department_node:
                result["employees_organization_skipped"] += 1
                result["issues"].append(
                    _issue(
                        "Employee",
                        "ParentKey",
                        code,
                        row_name,
                        "No unit ancestor could be resolved for the occupant's post.",
                    )
                )
            else:
                department_code = node.get("DepartmentCode")
                unit_code = department_node.get("DepartmentCode")
                if (
                    department_code not in (None, "")
                    and unit_code not in (None, "")
                    and department_code != unit_code
                ):
                    result["employees_organization_skipped"] += 1
                    result["issues"].append(
                        _issue(
                            "Employee",
                            "DepartmentCode",
                            code,
                            row_name,
                            "The occupant DepartmentCode differs from its NodeKey-derived unit.",
                        )
                    )
                elif department_node["NodeKey"] not in department_map:
                    result["employees_organization_skipped"] += 1
                    result["issues"].append(
                        _issue(
                            "Employee",
                            "department",
                            code,
                            row_name,
                            "The source unit did not produce a standard Department.",
                        )
                    )
                else:
                    candidate["department"] = department_map[department_node["NodeKey"]]

        job_title = _node_text(node.get("JobTitle"))
        if job_title and job_title in designation_map:
            candidate["designation"] = designation_map[job_title]
        else:
            result["employees_organization_skipped"] += 1
            result["issues"].append(
                _issue(
                    "Employee",
                    "JobTitle",
                    code,
                    row_name,
                    "JobTitle is empty or has no standard Designation.",
                )
            )

        group_code = _source_label(node.get("JobGroupCode"))
        if group_code and group_code in employee_grade_map:
            candidate["grade"] = employee_grade_map[group_code]
        elif node.get("JobGroupCode") not in (None, ""):
            result["employees_organization_skipped"] += 1
            result["issues"].append(
                _issue(
                    "Employee",
                    "JobGroupCode/JobGroupTitle",
                    code,
                    row_name,
                    "The source JobGroup has no standard Employee Grade.",
                )
            )

        if code in branch_map:
            candidate["branch"] = branch_map[code]

        source_cost_center = _node_text(node.get("CostCenterTitle"))
        if source_cost_center:
            candidate["payroll_cost_center"] = cost_center_map.get(source_cost_center)
            if not candidate["payroll_cost_center"]:
                result["issues"].append(
                    _issue(
                        "Employee",
                        "payroll_cost_center",
                        code,
                        row_name,
                        "The source CostCenterTitle has no valid standard Cost Center.",
                        source_cost_center,
                    )
                )
        elif complete_snapshot:
            # A blank source value is authoritative only for a complete snapshot;
            # the ownership marker below protects manually maintained values.
            candidate["payroll_cost_center"] = None

        # A post's ParentKey chain is the authoritative organizational path.
        # Empty post nodes may be traversed to the nearest occupied ancestor post;
        # never select among multiple occupants or infer from titles/rank.
        manager_name, manager_issue, manager_is_interim = _resolve_ancestor_manager(
            post,
            nodes,
            occupants_by_post,
            employees_by_code,
            employee.name,
            occupant=node,
            direct_posts_by_unit=direct_posts_by_unit,
            posts_by_unit=posts_by_unit,
        )
        if manager_issue:
            result["reports_to_unresolved"] += 1
            result["issues"].append(
                _issue(
                    "Employee",
                    "reports_to",
                    code,
                    row_name,
                    manager_issue,
                )
            )
        elif manager_name:
            candidate["reports_to"] = manager_name
            if frappe.get_meta("Employee").has_field("custom_rahkaran_interim_manager"):
                candidate["custom_rahkaran_interim_manager"] = int(manager_is_interim)
        candidates_by_code.setdefault(code, []).append((employee, candidate, node, row_name))

    # An Employee with multiple source posts is updated only for fields whose
    # values agree across every reported assignment.
    assignments = {}
    for code, candidates in candidates_by_code.items():
        # A full snapshot can clear a marked interim edge or a link to a manager
        # absent from the source. Other unresolved reports_to links may be manual.
        has_managed_interim_manager = any(
            bool(employee.get("custom_rahkaran_interim_manager"))
            for employee, _candidate, _node, _name in candidates
        )
        has_manager_absent_from_complete_source = any(
            employee.get("reports_to") and employee.get("reports_to") not in source_employee_names
            for employee, _candidate, _node, _name in candidates
        )
        may_clear_unresolved_manager = bool(
            complete_snapshot
            and (has_managed_interim_manager or has_manager_absent_from_complete_source)
        )
        field_values = {}
        for fieldname in (
            "department",
            "designation",
            "branch",
            "grade",
            "reports_to",
            "custom_rahkaran_interim_manager",
            "payroll_cost_center",
        ):
            values = {candidate[fieldname] for _employee, candidate, _node, _name in candidates}
            if len(values) > 1:
                result["employees_organization_skipped"] += 1
                first = candidates[0]
                result["issues"].append(
                    _issue(
                        "Employee",
                        fieldname,
                        code,
                        first[3],
                        "Multiple occupant posts give conflicting values for this Employee field.",
                    )
                )
                if fieldname in {
                    "reports_to",
                    "custom_rahkaran_interim_manager",
                } and may_clear_unresolved_manager:
                    # The complete source snapshot no longer proves one manager.
                    # Clear only a stale integration edge or a manager absent from source.
                    field_values[fieldname] = None
                continue
            value = next(iter(values))
            if value is not None:
                field_values[fieldname] = value
            elif complete_snapshot and fieldname == "payroll_cost_center":
                field_values[fieldname] = None
            elif may_clear_unresolved_manager and fieldname in {
                "reports_to",
                "custom_rahkaran_interim_manager",
            }:
                field_values[fieldname] = None
        if field_values:
            assignments[candidates[0][0].name] = (code, candidates[0][3], field_values)

    current_managers = {
        row.name: row.reports_to
        for row in frappe.get_all(
            "Employee", fields=["name", "reports_to"], limit_page_length=50000
        )
    }
    proposed_managers = {
        name: values["reports_to"]
        for name, (_code, _name, values) in assignments.items()
        if values.get("reports_to")
    }
    invalid_manager_edges = set()
    for employee_name, manager_name in proposed_managers.items():
        seen = {employee_name}
        current = manager_name
        while current:
            if current in seen:
                invalid_manager_edges.add(employee_name)
                break
            seen.add(current)
            current = proposed_managers.get(current, current_managers.get(current))

    for index, (employee_name, (code, row_name, values)) in enumerate(assignments.items()):
        if employee_name in invalid_manager_edges:
            values = {
                field: value
                for field, value in values.items()
                if field not in {"reports_to", "custom_rahkaran_interim_manager"}
            }
            result["employees_organization_skipped"] += 1
            result["issues"].append(
                _issue(
                    "Employee",
                    "reports_to",
                    code,
                    row_name,
                    "The proposed reports_to relationship creates an Employee hierarchy cycle.",
                )
            )
        if not values:
            continue
        current_fields = list(values)
        if "payroll_cost_center" in values:
            current_fields.append("custom_rahkaran_managed_payroll_cost_center")
        current = (
            frappe.db.get_value("Employee", employee_name, current_fields, as_dict=True) or {}
        )
        proposed_manager = values.get("reports_to")
        existing_manager = current.get("reports_to")
        if (
            proposed_manager
            and existing_manager
            and proposed_manager != existing_manager
            and not current.get("custom_rahkaran_interim_manager")
        ):
            # Unmarked links may be manager-maintained or previously established
            # source links. Only integration-marked inferred links are rewritten
            # automatically; manual and direct links require review.
            values.pop("reports_to", None)
            values.pop("custom_rahkaran_interim_manager", None)
            result["issues"].append(
                _issue(
                    "Employee",
                    "reports_to",
                    code,
                    row_name,
                    "A non-integration-owned manager link was preserved for review.",
                    personnel_code=code,
                )
            )
        if "payroll_cost_center" in values:
            expected_center = values["payroll_cost_center"]
            managed_center = bool(current.get("custom_rahkaran_managed_payroll_cost_center"))
            current_center = current.get("payroll_cost_center")
            if expected_center and current_center and not managed_center:
                if current_center != expected_center:
                    result["issues"].append(
                        _issue(
                            "Employee",
                            "payroll_cost_center",
                            code,
                            row_name,
                            "A manually assigned Employee Cost Center was preserved.",
                        )
                    )
                values.pop("payroll_cost_center", None)
            elif expected_center:
                values["custom_rahkaran_managed_payroll_cost_center"] = 1
            elif complete_snapshot and managed_center:
                values["payroll_cost_center"] = None
                values["custom_rahkaran_managed_payroll_cost_center"] = 0
        changed = {field: value for field, value in values.items() if current.get(field) != value}
        if not changed:
            result["employees_organization_unchanged"] += 1
            continue
        # Frappe's db.set_value may add the ``modified`` timestamp to a dict
        # passed as ``update``. Keep the requested organization fields separate
        # so bookkeeping never treats that framework metadata as an org field.
        changed_fields = tuple(changed)
        if not dry_run:
            frappe.db.savepoint(f"rahkaran_employee_org_{index}")
            try:
                # Targeted standard-field update avoids Employee.on_update side effects
                # that modify the linked User; account lifecycle is out of this sync phase.
                frappe.db.set_value("Employee", employee_name, dict(changed), update_modified=True)
                if "reports_to" in changed:
                    frappe.get_doc("Employee", employee_name).update_nsm_model()
            except Exception as exc:
                frappe.db.rollback(save_point=f"rahkaran_employee_org_{index}")
                result["employees_organization_skipped"] += 1
                result["issues"].append(
                    _issue(
                        "Employee",
                        ", ".join(changed),
                        code,
                        row_name,
                        "ERPNext rejected the Employee organization update.",
                        str(exc),
                    )
                )
                continue
        for fieldname in changed_fields:
            if fieldname == "custom_rahkaran_interim_manager":
                continue
            counter = {
                "grade": "employee_grade_links_updated",
                "reports_to": "reports_to_updated",
                "payroll_cost_center": "employee_cost_center_links_updated",
            }.get(fieldname)
            if not counter and not fieldname.startswith("custom_rahkaran_managed_"):
                counter = f"{fieldname}_links_updated"
            if not counter:
                continue
            result[counter] += 1
    department_updates = _sync_department_payroll_cost_centers(
        assignments, complete_snapshot=complete_snapshot, dry_run=dry_run
    )
    result["department_cost_center_links_updated"] = department_updates["updated"]
    result["issues"].extend(department_updates["issues"])

    approvers = _sync_employee_and_department_approvers(
        assignments,
        employees_by_code,
        department_map,
        complete_snapshot=complete_snapshot,
        dry_run=dry_run,
    )
    for fieldname in (
        "employee_approvers_updated",
        "department_approvers_updated",
        "approver_roles_added",
        "approver_roles_removed",
    ):
        result[fieldname] = approvers[fieldname]
    result["issues"].extend(approvers["issues"])
    if not dry_run and (
        result["department_links_updated"]
        or result["designation_links_updated"]
        or result["branch_links_updated"]
        or result["employee_grade_links_updated"]
        or result["reports_to_updated"]
    ):
        frappe.clear_cache(doctype="Employee")
    memberships = _sync_employee_group_memberships(
        occupants,
        employees_by_code,
        employee_group_map,
        dry_run=dry_run,
        complete_snapshot=complete_snapshot,
    )
    for fieldname, value in memberships.items():
        if fieldname == "issues":
            result["issues"].extend(value)
        else:
            result[fieldname] = value
    return result


def _sync_department_payroll_cost_centers(assignments, *, complete_snapshot, dry_run=False):
    result = {"updated": 0, "issues": []}
    centers_by_department = {}
    for _employee_name, (_code, _row_name, values) in assignments.items():
        department = values.get("department")
        center = values.get("payroll_cost_center")
        if department and center:
            centers_by_department.setdefault(department, set()).add(center)

    marker = "custom_rahkaran_managed_payroll_cost_center"
    if not frappe.get_meta("Department").has_field(marker):
        if centers_by_department:
            result["issues"].append(
                _issue("Department", marker, "", "",
                       "The Department Cost Center ownership field is not installed.")
            )
        return result

    managed_departments = set()
    if complete_snapshot:
        managed_departments = set(
            frappe.get_all(
                "Department",
                filters={marker: 1},
                pluck="name",
                limit_page_length=50000,
            )
        )
    for department in sorted(set(centers_by_department) | managed_departments):
        centers = centers_by_department.get(department, set())
        if not centers:
            if not complete_snapshot or department not in managed_departments:
                continue
            current = frappe.db.get_value(
                "Department", department, ["payroll_cost_center", marker], as_dict=True
            )
            if not current or not current.get(marker):
                continue
            if dry_run:
                result["updated"] += 1
                continue
            savepoint = f"rahkaran_department_cc_clear_{len(result['issues'])}"
            frappe.db.savepoint(savepoint)
            try:
                frappe.db.set_value(
                    "Department",
                    department,
                    {"payroll_cost_center": None, marker: 0},
                    update_modified=True,
                )
                result["updated"] += 1
            except Exception as exc:
                frappe.db.rollback(save_point=savepoint)
                result["issues"].append(
                    _issue(
                        "Department",
                        "payroll_cost_center",
                        "",
                        department,
                        "An obsolete integration-managed Department Cost Center "
                        "could not be cleared.",
                        str(exc),
                    )
                )
            continue
        if len(centers) != 1:
            result["issues"].append(
                _issue(
                    "Department",
                    "payroll_cost_center",
                    "",
                    department,
                    "Employees in this Department use multiple source Cost Centers; "
                    "no default was assigned.",
                )
            )
            continue
        expected = next(iter(centers))
        current = frappe.db.get_value(
            "Department", department, ["payroll_cost_center", marker], as_dict=True
        )
        if not current:
            continue
        if current.payroll_cost_center == expected:
            continue
        if current.payroll_cost_center and not current.get(marker):
            result["issues"].append(
                _issue("Department", "payroll_cost_center", "", department,
                       "A manually maintained Department Cost Center was preserved.")
            )
            continue
        if dry_run:
            result["updated"] += 1
            continue
        frappe.db.savepoint("rahkaran_department_payroll_cost_center")
        try:
            frappe.db.set_value(
                "Department",
                department,
                {"payroll_cost_center": expected, marker: 1},
                update_modified=True,
            )
            result["updated"] += 1
        except Exception as exc:
            frappe.db.rollback(save_point="rahkaran_department_payroll_cost_center")
            result["issues"].append(
                _issue("Department", "payroll_cost_center", "", department,
                       "ERPNext rejected the Department Cost Center update.", str(exc))
            )
    return result


def _sync_employee_and_department_approvers(
    assignments, employees_by_code, department_map, *, complete_snapshot, dry_run=False
):
    """Set standard approver links only from a verified reports_to Employee."""
    result = {
        "employee_approvers_updated": 0,
        "department_approvers_updated": 0,
        "approver_roles_added": 0,
        "approver_roles_removed": 0,
        "issues": [],
    }
    employee_meta = frappe.get_meta("Employee")
    approver_fields = {
        "leave_approver": ("custom_rahkaran_managed_leave_approver", "Leave Approver"),
        "expense_approver": ("custom_rahkaran_managed_expense_approver", "Expense Approver"),
        "shift_request_approver": (
            "custom_rahkaran_managed_shift_request_approver",
            "Leave Approver",
        ),
    }
    desired_roles = {}
    managers_by_department = {}
    for employee_index, (employee_name, (code, row_name, values)) in enumerate(
        assignments.items()
    ):
        if "reports_to" not in values:
            continue
        manager_name = values.get("reports_to")
        desired_user = None
        if manager_name:
            manager = frappe.db.get_value(
                "Employee", manager_name, ["user_id", "status", "employee_name"], as_dict=True
            )
            if manager and manager.status == "Active" and manager.user_id:
                user = frappe.db.get_value("User", manager.user_id, ["enabled"], as_dict=True)
                if user and user.enabled and employee_name != manager_name:
                    desired_user = manager.user_id
                else:
                    result["issues"].append(
                        _issue("Employee", "reports_to", code, row_name,
                               "The direct manager has no enabled User account.", manager_name)
                    )
            elif manager:
                result["issues"].append(
                    _issue(
                        "Employee",
                        "reports_to",
                        code,
                        row_name,
                        "The direct manager is not an active Employee with a valid User.",
                        manager_name,
                    )
                )
            else:
                result["issues"].append(
                    _issue("Employee", "reports_to", code, row_name,
                           "The direct manager Employee could not be resolved.", manager_name)
                )

        department = values.get("department") or frappe.db.get_value(
            "Employee", employee_name, "department"
        )
        if desired_user and department:
            managers_by_department.setdefault(department, set()).add(desired_user)

        changed = {}
        for fieldname, (marker, _role) in approver_fields.items():
            if not employee_meta.has_field(fieldname) or not employee_meta.has_field(marker):
                result["issues"].append(
                    _issue(
                        "Employee",
                        fieldname,
                        code,
                        row_name,
                        "The standard approver field or Rahkaran ownership marker is unavailable.",
                    )
                )
                continue
            current = frappe.db.get_value(
                "Employee", employee_name, [fieldname, marker], as_dict=True
            )
            if desired_user:
                if current.get(fieldname) == desired_user:
                    desired_roles.setdefault(desired_user, set()).add(_role)
                    continue
                if current.get(fieldname) and not current.get(marker):
                    result["issues"].append(
                        _issue("Employee", fieldname, code, row_name,
                               "A manually assigned approver was preserved.")
                    )
                    continue
                changed[fieldname] = desired_user
                changed[marker] = 1
                desired_roles.setdefault(desired_user, set()).add(_role)
            elif complete_snapshot and current.get(marker):
                changed[fieldname] = None
                changed[marker] = 0
        if changed:
            if dry_run:
                result["employee_approvers_updated"] += sum(
                    1 for key in changed if key in approver_fields
                )
            else:
                savepoint = f"rahkaran_employee_approver_{employee_index}"
                frappe.db.savepoint(savepoint)
                try:
                    frappe.db.set_value("Employee", employee_name, changed, update_modified=True)
                    result["employee_approvers_updated"] += sum(
                        1 for key in changed if key in approver_fields
                    )
                except Exception as exc:
                    frappe.db.rollback(save_point=savepoint)
                    result["issues"].append(
                        _issue("Employee", ", ".join(changed), code, row_name,
                               "ERPNext rejected the Employee approver update.", str(exc))
                    )

    dept_meta = frappe.get_meta("Department")
    managed_row_field = "custom_rahkaran_managed"
    approver_meta = frappe.get_meta("Department Approver")
    department_tables = {
        "leave_approvers": "Leave Approver",
        "expense_approvers": "Expense Approver",
        "shift_request_approver": "Leave Approver",
    }
    departments_to_process = set(department_map.values())
    for department_index, department in enumerate(
        sorted(departments_to_process | set(managers_by_department))
    ):
        approvers = managers_by_department.get(department, set())
        if not approvers and not complete_snapshot:
            continue
        if len(approvers) != 1:
            if not approvers and complete_snapshot:
                try:
                    doc = frappe.get_doc("Department", department)
                    changed = False
                    for table in department_tables:
                        if not dept_meta.has_field(table):
                            continue
                        rows = list(doc.get(table) or [])
                        keep = [row for row in rows if not row.get(managed_row_field)]
                        if len(keep) != len(rows):
                            doc.set(table, keep)
                            changed = True
                    if changed:
                        if not dry_run:
                            doc.save(ignore_permissions=True)
                        result["department_approvers_updated"] += 1
                except Exception as exc:
                    result["issues"].append(
                        _issue(
                            "Department",
                            "approver",
                            "",
                            department,
                            "Stale integration-managed approvers could not be removed.",
                            str(exc),
                        )
                    )
                continue
            if len(approvers) > 1:
                # Ambiguous source relations are not replaced, and existing
                # integration-managed rows remain valid until a later snapshot
                # resolves the unit manager.
                for table, role in department_tables.items():
                    if not dept_meta.has_field(table):
                        continue
                    for row in frappe.get_all(
                        "Department Approver",
                        filters={
                            "parent": department,
                            "parentfield": table,
                            managed_row_field: 1,
                        },
                        fields=["approver"],
                        limit_page_length=1000,
                    ):
                        if row.approver:
                            desired_roles.setdefault(row.approver, set()).add(role)
            result["issues"].append(
                _issue(
                    "Department",
                    "approver",
                    "",
                    department,
                    "Multiple direct managers apply to this Department; "
                    "no default approver was selected.",
                )
            )
            continue
        approver = next(iter(approvers))
        if not approver_meta.has_field(managed_row_field):
            result["issues"].append(
                _issue("Department", managed_row_field, "", department,
                       "The Department Approver ownership field is not installed.")
            )
            continue
        for table, role in department_tables.items():
            if not dept_meta.has_field(table):
                continue
            try:
                doc = frappe.get_doc("Department", department)
                rows = list(doc.get(table) or [])
                if any(row.approver == approver and not row.get(managed_row_field) for row in rows):
                    rows = [row for row in rows if not row.get(managed_row_field)]
                else:
                    rows = [row for row in rows if not row.get(managed_row_field)]
                    rows.insert(0, {"approver": approver, managed_row_field: 1})
                before = [
                    (row.approver, int(row.get(managed_row_field) or 0))
                    for row in doc.get(table) or []
                ]
                after = [
                    (row.get("approver"), int(row.get(managed_row_field) or 0))
                    for row in rows
                ]
                if before != after:
                    if dry_run:
                        result["department_approvers_updated"] += 1
                    else:
                        savepoint = f"rahkaran_department_approver_{department_index}_{table}"
                        frappe.db.savepoint(savepoint)
                        try:
                            doc.set(table, rows)
                            doc.save(ignore_permissions=True)
                        except Exception:
                            frappe.db.rollback(
                                save_point=savepoint
                            )
                            raise
                        result["department_approvers_updated"] += 1
                desired_roles.setdefault(approver, set()).add(role)
            except Exception as exc:
                result["issues"].append(
                    _issue("Department", table, "", department,
                           "ERPNext rejected the Department approver update.", str(exc))
                )

    role_marker = "custom_rahkaran_managed_approver_roles"
    for user_name, roles in desired_roles.items():
        outcome = _reconcile_approver_roles(user_name, roles, role_marker, dry_run=dry_run)
        result["approver_roles_added"] += outcome["added"]
        result["approver_roles_removed"] += outcome["removed"]
        if outcome["error"]:
            result["issues"].append(
                _issue("User", "roles", "", user_name,
                       "The standard approver roles could not be synchronized.", outcome["error"])
            )
    if not frappe.get_meta("User").has_field(role_marker):
        if desired_roles:
            result["issues"].append(
                _issue("User", role_marker, "", "",
                       "The approver role ownership field is not installed.")
            )
    elif complete_snapshot:
        for user_name in frappe.get_all(
            "User", filters={role_marker: ["is", "set"]}, pluck="name", limit_page_length=50000
        ):
            if user_name in desired_roles:
                continue
            outcome = _reconcile_approver_roles(
                user_name, set(), role_marker, dry_run=dry_run
            )
            result["approver_roles_removed"] += outcome["removed"]
    return result


def _reconcile_approver_roles(user_name, desired_roles, marker, *, dry_run=False):
    import json

    result = {"added": 0, "removed": 0, "error": None}
    if not frappe.get_meta("User").has_field(marker):
        return result
    try:
        user = frappe.get_doc("User", user_name)
        if not user.enabled:
            return result
        try:
            managed = set(json.loads(user.get(marker) or "[]"))
        except (TypeError, ValueError):
            managed = set()
        current = set(frappe.get_roles(user_name))
        roles_to_manage = set()
        for role in desired_roles:
            if not frappe.db.exists("Role", role):
                raise ValueError(_("The standard role {0} does not exist.").format(role))
            if role in current:
                if role in managed:
                    roles_to_manage.add(role)
                continue
            if not dry_run:
                user.add_roles(role)
            managed.add(role)
            roles_to_manage.add(role)
            result["added"] += 1
        for role in managed - roles_to_manage:
            if role in set(frappe.get_roles(user_name)):
                if not dry_run:
                    user.remove_roles(role)
                result["removed"] += 1
            managed.remove(role)
        if not dry_run:
            user.db_set(marker, json.dumps(sorted(managed)), update_modified=False)
    except Exception as exc:
        result["error"] = str(exc)
    return result


def _resolve_ancestor_manager(
    post,
    nodes,
    occupants_by_post,
    employees_by_code,
    employee_name,
    *,
    occupant=None,
    direct_posts_by_unit=None,
    posts_by_unit=None,
):
    """Resolve a manager using post responsibility and the real source tree.

    An occupied higher-responsibility ancestor Post wins. If that path is
    vacant or ambiguous, a unique higher-responsibility occupant in the same
    unit may act as its substitute. Only the selected unit leader can ascend
    to parent Units to resolve their own manager. Group code breaks ties only
    among occupants at the same PostTitle responsibility level.
    """
    if not post:
        return None, None, False

    direct_posts_by_unit = direct_posts_by_unit or {}
    posts_by_unit = posts_by_unit or _posts_by_unit(nodes)
    unit_key = _nearest_unit_key(post, nodes)
    post_rank = _post_responsibility_rank(post.get("PostTitle"))
    current_group = _group_code(occupant.get("JobGroupCode")) if occupant else None
    current_key = post.get("ParentKey")
    visited = {post.get("NodeKey")}
    unresolved = []

    # First honor a structurally explicit supervisor in the same unit.
    while current_key:
        if current_key in visited:
            return None, "The source path for reports_to contains a cycle.", False
        visited.add(current_key)
        ancestor = nodes.get(current_key)
        if not ancestor:
            return None, "The source path for reports_to has a missing parent node.", False
        if ancestor.get("NodeType") == "پست":
            manager_occupants = occupants_by_post.get(current_key, [])
            if not manager_occupants:
                unresolved.append(_("The structural supervisor Post is vacant."))
            else:
                selected, ambiguous = _select_post_occupant(
                    ancestor,
                    manager_occupants,
                    employees_by_code,
                    employee_name,
                    post_rank,
                    current_group,
                )
                if selected:
                    return selected, None, False
                if ambiguous:
                    unresolved.append(
                        _("The structural supervisor Post has no unique eligible occupant.")
                    )
            current_key = ancestor.get("ParentKey")
            continue
        if ancestor.get("NodeType") == "واحد":
            break
        current_key = ancestor.get("ParentKey")

    # A vacant or ambiguous direct manager can be substituted only from this
    # exact unit. Move from the employee's nearest responsibility level toward
    # more senior levels; do not jump to a parent unit for ordinary staff.
    if unit_key and post_rank is not None:
        unit_choice, unit_ambiguous = _select_unit_supervisor(
            unit_key,
            nodes,
            posts_by_unit,
            occupants_by_post,
            employees_by_code,
            employee_name,
            post_rank,
            current_group,
        )
        if unit_choice:
            return unit_choice, None, True
        if unit_ambiguous:
            unresolved.append(
                _("No unique higher-responsibility occupant could be selected in this unit.")
            )

    # Only the uniquely selected unit leader/substitute may resolve upward.
    if unit_key and occupant and _is_selected_unit_leader(
        unit_key, nodes, posts_by_unit, occupants_by_post, employees_by_code, employee_name
    ):
        upper_unit_key = _parent_unit_key(unit_key, nodes)
        while upper_unit_key:
            if upper_unit_key in visited:
                return None, _("The source path for reports_to contains a cycle."), False
            visited.add(upper_unit_key)
            candidate, ambiguous = _unit_leader(
                upper_unit_key, nodes, posts_by_unit, occupants_by_post, employees_by_code,
                employee_name,
            )
            if candidate:
                candidate_rank = _post_responsibility_rank(candidate[1].get("PostTitle"))
                candidate_group = _group_code(candidate[2].get("JobGroupCode"))
                if _is_more_responsible(candidate_rank, candidate_group, post_rank, current_group):
                    return candidate[0], None, True
            if ambiguous:
                unresolved.append(_("The parent Unit has multiple equally ranked leaders."))
            upper_unit_key = _parent_unit_key(upper_unit_key, nodes)

    issue = unresolved[0] if unresolved else _(
        "No verified higher-responsibility manager was found in the employee's unit or "
        "eligible parent-unit path."
    )
    return None, issue, False


_POST_RESPONSIBILITY_ROLES = (
    ("کارشناس مسئول", 2),
    ("مسئول ارشد", 2),
    ("مدیرعامل", 0),
    ("مدیر عامل", 0),
    ("مدیر", 0),
    ("رئیس", 1),
    ("مسئول", 3),
    ("ارشد", 3),
    ("کارشناس", 4),
    ("کاردان", 5),
    ("تکنسین", 5),
    ("اپراتور", 5),
    ("کارمند", 5),
    ("کارگر", 5),
)


def _post_responsibility_rank(value):
    title = _node_text(value)
    if not title:
        return None
    # Some workbook exports append a role after " - "; the live report uses
    # descriptive PostTitle values whose leading words encode the role.
    normalized = title.replace("–", "-").replace("—", "-").strip()
    role = normalized.rsplit("-", 1)[-1].strip()
    for label, rank in _POST_RESPONSIBILITY_ROLES:
        if _post_title_starts_with_role(role, label):
            return rank
    # Live OrganizationalPostJobs PostTitle starts with responsibility terms.
    for label, rank in _POST_RESPONSIBILITY_ROLES:
        if _post_title_starts_with_role(normalized, label):
            return rank
    # Explicit executive/support titles are retained as reportee-level roles.
    # Titles with unresolved leadership signals are left unranked instead of
    # being promoted or assigned to an upper unit by guesswork.
    unresolved_leadership_prefixes = (
        "معاون",
        "سرپرست",
        "عضو هیئت مدیره",
        "دستیار",
        "منشی",
        "مدیر",
        "رئیس",
        "مسئول",
        "کارشناس",
        "کاردان",
    )
    if normalized.startswith(unresolved_leadership_prefixes):
        return None
    return 5


def _post_title_starts_with_role(title, role):
    if title == role:
        return True
    if not title.startswith(role):
        return False
    remainder = title[len(role) :]
    return bool(
        remainder
        and (
            remainder[0].isspace()
            or remainder[0] in "*(*"
            or (remainder[0].isascii() and remainder[0].isalpha())
        )
    )


def _group_code(value):
    value = _source_label(value)
    if not value:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_more_responsible(candidate_rank, candidate_group, employee_rank, employee_group):
    if candidate_rank is None or employee_rank is None:
        return False
    if candidate_rank < employee_rank:
        return True
    return (
        candidate_rank == employee_rank
        and candidate_group is not None
        and employee_group is not None
        and candidate_group > employee_group
    )


def _nearest_unit_key(node, nodes):
    current = node
    seen = set()
    while current:
        key = current.get("NodeKey")
        if not key or key in seen:
            return None
        seen.add(key)
        if current.get("NodeType") == "واحد":
            return key
        parent_key = current.get("ParentKey")
        current = nodes.get(parent_key) if parent_key else None
    return None


def _posts_by_unit(nodes):
    result = {}
    for node in nodes.values():
        if node.get("NodeType") == "پست":
            unit_key = _nearest_unit_key(node, nodes)
            if unit_key:
                result.setdefault(unit_key, []).append(node["NodeKey"])
    return result


def _parent_unit_key(unit_key, nodes):
    current = nodes.get(unit_key)
    seen = {unit_key}
    while current and current.get("ParentKey"):
        key = current.get("ParentKey")
        if key in seen:
            return None
        seen.add(key)
        parent = nodes.get(key)
        if not parent:
            return None
        if parent.get("NodeType") == "واحد":
            return key
        current = parent
    return None


def _post_employee_candidates(post, occupants_by_post, employees_by_code, employee_name):
    candidates = []
    for source_occupant in occupants_by_post.get(post.get("NodeKey"), []):
        code = _node_text(source_occupant.get("EmployeeCode"))
        matches = employees_by_code.get(code, []) if code else []
        if len(matches) != 1 or matches[0].name == employee_name:
            continue
        candidates.append((matches[0].name, post, source_occupant))
    return candidates


def _select_post_occupant(
    post, source_occupants, employees_by_code, employee_name, employee_rank, employee_group
):
    candidates = []
    for source_occupant in source_occupants:
        code = _node_text(source_occupant.get("EmployeeCode"))
        matches = employees_by_code.get(code, []) if code else []
        if len(matches) != 1 or matches[0].name == employee_name:
            continue
        rank = _post_responsibility_rank(post.get("PostTitle"))
        if employee_rank is None or rank is None:
            # A unique occupant on the actual ancestor Post is explicit source
            # evidence; unknown labels are never used for substitute ranking.
            candidates.append((matches[0].name, post, source_occupant, None))
        elif _is_more_responsible(
            rank, _group_code(source_occupant.get("JobGroupCode")), employee_rank, employee_group
        ):
            candidates.append((matches[0].name, post, source_occupant, rank))
    if len(candidates) == 1:
        return candidates[0][0], False
    if len(candidates) > 1:
        selected = _unique_highest_group(candidates)
        return (selected[0], False) if selected else (None, True)
    return None, bool(source_occupants)


def _unique_highest_group(candidates):
    groups = [candidate[2].get("JobGroupCode") for candidate in candidates]
    parsed = [_group_code(group) for group in groups]
    if any(group is None for group in parsed):
        return None
    highest = max(parsed)
    matches = [
        candidate
        for candidate, group in zip(candidates, parsed, strict=True)
        if group == highest
    ]
    return matches[0] if len(matches) == 1 else None


def _select_unit_supervisor(
    unit_key,
    nodes,
    posts_by_unit,
    occupants_by_post,
    employees_by_code,
    employee_name,
    employee_rank,
    employee_group,
):
    ranked = {}
    ambiguous = False
    for post_key in posts_by_unit.get(unit_key, []):
        post = nodes[post_key]
        rank = _post_responsibility_rank(post.get("PostTitle"))
        if rank is None:
            continue
        for candidate in _post_employee_candidates(
            post, occupants_by_post, employees_by_code, employee_name
        ):
            group = _group_code(candidate[2].get("JobGroupCode"))
            if _is_more_responsible(rank, group, employee_rank, employee_group):
                ranked.setdefault(rank, []).append(candidate)
    for rank in sorted(ranked, reverse=True):
        candidates = ranked[rank]
        if len(candidates) == 1:
            return candidates[0][0], ambiguous
        selected = _unique_highest_group(candidates)
        if selected:
            return selected[0], ambiguous
        ambiguous = True
    return None, ambiguous


def _unit_leader(
    unit_key,
    nodes,
    posts_by_unit,
    occupants_by_post,
    employees_by_code,
    exclude_name=None,
):
    candidates_by_employee = {}
    for post_key in posts_by_unit.get(unit_key, []):
        post = nodes[post_key]
        rank = _post_responsibility_rank(post.get("PostTitle"))
        # A manager/substitute must have an explicitly managerial responsibility
        # level. Individual contributors are never escalated to parent units.
        if rank is None or rank > 3:
            continue
        for candidate in _post_employee_candidates(
            post, occupants_by_post, employees_by_code, exclude_name
        ):
            old = candidates_by_employee.get(candidate[0])
            candidate_rank = _post_responsibility_rank(candidate[1].get("PostTitle"))
            old_rank = _post_responsibility_rank(old[1].get("PostTitle")) if old else None
            if old is None or candidate_rank < old_rank:
                candidates_by_employee[candidate[0]] = candidate
    candidates = list(candidates_by_employee.values())
    if not candidates:
        return None, False
    best_rank = min(
        _post_responsibility_rank(candidate[1].get("PostTitle")) for candidate in candidates
    )
    best = [
        candidate
        for candidate in candidates
        if _post_responsibility_rank(candidate[1].get("PostTitle")) == best_rank
    ]
    if len(best) == 1:
        return best[0], False
    selected = _unique_highest_group(best)
    return (selected, False) if selected else (None, True)


def _is_selected_unit_leader(
    unit_key, nodes, posts_by_unit, occupants_by_post, employees_by_code, employee_name
):
    # Include the target employee while evaluating leadership; the helper's
    # candidate builder excludes one employee only when explicitly requested.
    candidates_by_employee = {}
    for post_key in posts_by_unit.get(unit_key, []):
        post = nodes[post_key]
        rank = _post_responsibility_rank(post.get("PostTitle"))
        if rank is None or rank > 3:
            continue
        for source_occupant in occupants_by_post.get(post_key, []):
            code = _node_text(source_occupant.get("EmployeeCode"))
            matches = employees_by_code.get(code, []) if code else []
            if len(matches) == 1:
                candidate = (matches[0].name, post, source_occupant)
                old = candidates_by_employee.get(matches[0].name)
                if old is None or rank < _post_responsibility_rank(old[1].get("PostTitle")):
                    candidates_by_employee[matches[0].name] = candidate
    candidates = list(candidates_by_employee.values())
    if not candidates:
        return False
    best_rank = min(
        _post_responsibility_rank(candidate[1].get("PostTitle")) for candidate in candidates
    )
    best = [
        candidate
        for candidate in candidates
        if _post_responsibility_rank(candidate[1].get("PostTitle")) == best_rank
    ]
    selected = best[0] if len(best) == 1 else _unique_highest_group(best)
    return bool(selected and selected[0] == employee_name)


def _sync_employee_group_memberships(
    occupants, employees_by_code, employee_group_map, *, dry_run=False, complete_snapshot=False
):
    """Maintain only integration-owned memberships in the standard Employee Group table."""
    from collections import defaultdict

    result = {
        "employee_group_members_added": 0,
        "employee_group_members_removed": 0,
        "employee_group_members_unchanged": 0,
        "issues": [],
    }
    if not frappe.get_meta("Employee Group").has_field("custom_rahkaran_job_class_title"):
        if employee_group_map:
            result["issues"].append(
                _issue(
                    "Employee Group",
                    "custom_rahkaran_job_class_title",
                    "",
                    "",
                    "The Rahkaran occupational category field is not installed.",
                )
            )
        return result

    desired = defaultdict(set)
    employee_by_name = {}
    source_groups = defaultdict(set)
    protected = set()
    for node in occupants:
        code = _node_text(node.get("EmployeeCode"))
        title = _node_text(node.get("JobClassTitle"))
        if not code or not title:
            continue
        employees = employees_by_code.get(code, [])
        if len(employees) != 1:
            continue
        employee = employees[0]
        employee_by_name[employee.name] = employee
        source_groups[employee.name].add(title)
        group_name = employee_group_map.get(title)
        if group_name:
            desired[employee.name].add(group_name)
        else:
            protected.add(employee.name)
            result["issues"].append(
                _issue(
                    "Employee",
                    "JobClassTitle",
                    code,
                    _node_text(node.get("EmployeeName")),
                    "The occupational category has no standard Employee Group mapping.",
                    personnel_code=code,
                )
            )
    for employee_name, titles in source_groups.items():
        if len(titles) > 1:
            protected.add(employee_name)
            desired.pop(employee_name, None)
            employee = employee_by_name[employee_name]
            result["issues"].append(
                _issue(
                    "Employee",
                    "JobClassTitle",
                    employee.employee_number,
                    employee.employee_name,
                    "Multiple occupational categories map to one employee; existing memberships "
                    "were preserved.",
                    personnel_code=employee.employee_number,
                )
            )

    grouped = defaultdict(set)
    for employee_name, group_names in desired.items():
        if employee_name not in protected:
            for group_name in group_names:
                grouped[group_name].add(employee_name)
    managed = frappe.get_all(
        "Employee Group",
        filters={"custom_rahkaran_job_class_title": ["is", "set"]},
        pluck="name",
        limit_page_length=50000,
    )
    group_names = set(grouped)
    if complete_snapshot:
        group_names.update(managed)
    for index, group_name in enumerate(sorted(group_names)):
        group_exists = bool(frappe.db.exists("Employee Group", group_name))
        if not group_exists and not dry_run:
            continue
        try:
            group = frappe.get_doc("Employee Group", group_name) if group_exists else None
            wanted = grouped.get(group_name, set())
            present = (
                {row.employee for row in group.employee_list if row.employee} if group else set()
            )
            additions = wanted - present
            removals = (
                [
                    row
                    for row in group.employee_list
                    if row.get("custom_rahkaran_managed")
                    and row.employee
                    and row.employee not in wanted
                    and row.employee not in protected
                ]
                if group
                else []
            )
            result["employee_group_members_added"] += len(additions)
            result["employee_group_members_unchanged"] += len(wanted & present)
            if complete_snapshot:
                result["employee_group_members_removed"] += len(removals)
            if dry_run or (not additions and not (complete_snapshot and removals)):
                continue
            savepoint = f"rahkaran_group_members_{index}"
            frappe.db.savepoint(savepoint)
            try:
                if complete_snapshot:
                    for row in removals:
                        group.remove(row)
                for employee_name in sorted(additions):
                    employee = employee_by_name[employee_name]
                    group.append(
                        "employee_list",
                        {
                            "employee": employee_name,
                            "employee_name": employee.employee_name,
                            "user_id": employee.get("user_id"),
                            "custom_rahkaran_managed": 1,
                        },
                    )
                group.save(ignore_permissions=True)
            except Exception as exc:
                frappe.db.rollback(save_point=savepoint)
                result["issues"].append(
                    _issue(
                        "Employee Group",
                        "employee_list",
                        group_name,
                        "",
                        "ERPNext rejected the Employee Group membership update.",
                        str(exc),
                    )
                )
        except Exception as exc:
            result["issues"].append(
                _issue(
                    "Employee Group",
                    "employee_list",
                    group_name,
                    "",
                    "The Employee Group membership could not be read.",
                    str(exc),
                )
            )
    return result


def _node_text(value):
    return value.strip() if isinstance(value, str) else ""


def _issue(
    stage,
    field,
    source_value,
    employee_code,
    reason,
    detail=None,
    *,
    personnel_code="",
):
    # Employee rows pass personnel code in source_value; structural issues use
    # source_value as a NodeKey. The fourth argument is always a display name.
    employee_name = employee_code
    if stage == "Employee":
        employee_code, source_value = source_value, ""
    else:
        employee_code = personnel_code
    return {
        "stage": stage,
        "field": field,
        "source_value": source_value,
        "employee_code": employee_code,
        "employee_name": employee_name,
        "reason": _(reason),
        "detail": detail,
    }


def _optional_text(value):
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        return None
    return value


def _topological_order(nodes):
    """Place in-snapshot parents before children, retaining source order among peers."""
    remaining = set(nodes)
    ordered = []
    while remaining:
        ready = [
            key
            for key, node in nodes.items()
            if key in remaining
            and (
                not node.get("ParentKey")
                or node["ParentKey"] not in nodes
                or node["ParentKey"] not in remaining
            )
        ]
        if not ready:
            frappe.throw(_("The organization hierarchy contains a cycle."))
        ordered.extend(ready)
        remaining.difference_update(ready)
    return ordered


def _source_hierarchy_order(nodes):
    """Return a stable source-ordered preorder, with every parent before its children."""
    # Validate cycles first and keep malformed external-parent rows as independent roots,
    # matching the loss-preserving behavior of the organization snapshot.
    _topological_order(nodes)
    children = {key: [] for key in nodes}
    roots = []
    for key, node in nodes.items():
        parent = node.get("ParentKey")
        if parent in children:
            children[parent].append(key)
        else:
            roots.append(key)

    ordered = []
    stack = list(reversed(roots))
    while stack:
        key = stack.pop()
        ordered.append(key)
        stack.extend(reversed(children[key]))
    return ordered
