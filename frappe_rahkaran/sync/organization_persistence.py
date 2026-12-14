"""Idempotent persistence for validated Rahkaran organization snapshots."""

import json

import frappe
from frappe import _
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
    }
    ordered_keys = _topological_order(nodes)
    stale_names = _stale_link_names(nodes, complete_snapshot=complete_snapshot)
    if dry_run:
        for key in ordered_keys:
            result["updated" if frappe.db.exists(DOCTYPE, key) else "created"] += 1
        result["missing_parent_nodes"] = sum(
            1 for node in nodes.values() if node.get("ParentKey") and node["ParentKey"] not in nodes
        )
        result["stale_employee_links_cleared"] = len(stale_names)
        return result

    frappe.db.savepoint("rahkaran_organization_snapshot")
    try:
        for key in ordered_keys:
            node = nodes[key]
            parent_key = node.get("ParentKey")
            parent_node = parent_key if parent_key in nodes else None
            payload = json.dumps(
                graph.get("raw_rows", {}).get(key, node),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            values = {
                "node_key": key,
                "parent_key": parent_key,
                "parent_node": parent_node,
                "node_type": _optional_text(node.get("NodeType")),
                "node_title": _optional_text(node.get("NodeTitle")),
                # Preserve this as text. It is the only permitted cross-report join key.
                "employee_code": _optional_text(node.get("EmployeeCode")),
                "is_group": int(
                    bool(graph["children"].get(key))
                    or bool(frappe.db.exists(DOCTYPE, {"parent_node": key}))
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
        for node_name in stale_names:
            frappe.db.set_value(DOCTYPE, node_name, "employee", None, update_modified=False)
        result["stale_employee_links_cleared"] = len(stale_names)
        return result
    except Exception:
        frappe.db.rollback(save_point="rahkaran_organization_snapshot")
        raise


def _stale_link_names(nodes, *, complete_snapshot):
    if complete_snapshot is not True or not nodes:
        return []
    existing = frappe.get_all(
        DOCTYPE,
        filters={"employee": ["is", "set"]},
        fields=["name", "employee"],
        limit_page_length=50000,
    )
    return stale_employee_link_nodes(
        [(row.name, row.employee) for row in existing],
        nodes.keys(),
        complete_snapshot=True,
    )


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


def sync_standard_departments_and_designations(graph, company, dry_run=False):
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
    return result


def sync_employee_organization(graph, company, department_map, designation_map, dry_run=False):
    """Update only existing Employees' department, designation and verified manager links."""
    result = {
        "department_links_updated": 0,
        "designation_links_updated": 0,
        "reports_to_updated": 0,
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
                "department",
                "designation",
                "reports_to",
                "employee_name",
            ],
            limit_page_length=50000,
        ):
            employees_by_code.setdefault(employee.employee_number, []).append(employee)

    occupants_by_post = {}
    for node in occupants:
        occupants_by_post.setdefault(node.get("ParentKey"), []).append(node)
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
        if not row_name:
            row_name = employee.employee_name

        candidate = {"department": None, "designation": None, "reports_to": None}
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

        # The direct manager is the unique occupant of the explicit parent Post.
        # Do not infer a manager from titles, grade, names or a higher ancestor.
        parent_post = nodes.get(post.get("ParentKey")) if post and post.get("ParentKey") else None
        if parent_post and parent_post.get("NodeType") == "پست":
            manager_occupants = occupants_by_post.get(parent_post.get("NodeKey"), [])
            manager_codes = {
                item.get("EmployeeCode").strip()
                for item in manager_occupants
                if isinstance(item.get("EmployeeCode"), str) and item.get("EmployeeCode").strip()
            }
            if manager_occupants and (len(manager_occupants) != 1 or len(manager_codes) != 1):
                result["employees_organization_skipped"] += 1
                result["issues"].append(
                    _issue(
                        "Employee",
                        "reports_to",
                        code,
                        row_name,
                        "The direct parent Post has multiple occupants; manager is ambiguous.",
                    )
                )
            elif len(manager_codes) == 1:
                manager_code = next(iter(manager_codes))
                manager_matches = employees_by_code.get(manager_code, [])
                if len(manager_matches) != 1 or manager_matches[0].name == employee.name:
                    result["employees_organization_skipped"] += 1
                    result["issues"].append(
                        _issue(
                            "Employee",
                            "reports_to",
                            code,
                            row_name,
                            "Direct parent occupant is missing, ambiguous or self-referential.",
                        )
                    )
                else:
                    candidate["reports_to"] = manager_matches[0].name
        candidates_by_code.setdefault(code, []).append((employee, candidate, node, row_name))

    # An Employee with multiple source posts is updated only for fields whose
    # values agree across every reported assignment.
    assignments = {}
    for code, candidates in candidates_by_code.items():
        field_values = {}
        for fieldname in ("department", "designation", "reports_to"):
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
                continue
            value = next(iter(values))
            if value is not None:
                field_values[fieldname] = value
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
            values = {field: value for field, value in values.items() if field != "reports_to"}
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
        current = frappe.db.get_value("Employee", employee_name, list(values), as_dict=True) or {}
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
                frappe.db.set_value(
                    "Employee", employee_name, dict(changed), update_modified=True
                )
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
            result[
                f"{fieldname}_links_updated" if fieldname != "reports_to" else "reports_to_updated"
            ] += 1
    if not dry_run and (
        result["department_links_updated"]
        or result["designation_links_updated"]
        or result["reports_to_updated"]
    ):
        frappe.clear_cache(doctype="Employee")
    return result


def _node_text(value):
    return value.strip() if isinstance(value, str) else ""


def _issue(stage, field, source_value, employee_code, reason, detail=None):
    # Employee rows pass personnel code in source_value; structural issues use
    # source_value as a NodeKey. The fourth argument is always a display name.
    employee_name = employee_code
    if stage == "Employee":
        employee_code, source_value = source_value, ""
    else:
        employee_code = ""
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
    """Place in-snapshot parents before children; unknown parents become roots."""
    remaining = set(nodes)
    ordered = []
    while remaining:
        ready = sorted(
            key
            for key in remaining
            if not nodes[key].get("ParentKey")
            or nodes[key]["ParentKey"] not in nodes
            or nodes[key]["ParentKey"] not in remaining
        )
        if not ready:
            frappe.throw(_("The organization hierarchy contains a cycle."))
        ordered.extend(ready)
        remaining.difference_update(ready)
    return ordered
