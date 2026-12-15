"""Strict structural validation and indexing of Rahkaran organization rows."""


class OrganizationStructureError(ValueError):
    """The organization snapshot cannot be represented as an unambiguous tree."""


def _key(value, field):
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise OrganizationStructureError(f"{field} must be a string")
    return value.strip()


def build_organization_graph(rows):
    """Validate NodeKey/ParentKey and return a lossless node index.

    NodeType values and all other source fields are retained verbatim because
    their enumeration and target mapping are not part of the verified contract.
    Duplicate keys are rejected even when rows look alike, so a truncated or
    ambiguously flattened report can never drive a speculative update.
    """
    nodes = {}
    raw_rows = {}
    order = []
    for row_number, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise OrganizationStructureError(f"Row {row_number} is not an object")
        node_key = _key(row.get("NodeKey"), "NodeKey")
        if not node_key:
            raise OrganizationStructureError(f"Row {row_number} has no NodeKey")
        if node_key in nodes:
            raise OrganizationStructureError(f"Duplicate NodeKey: {node_key}")
        parent_key = _key(row.get("ParentKey"), "ParentKey")
        nodes[node_key] = {**row, "NodeKey": node_key, "ParentKey": parent_key or None}
        raw_rows[node_key] = dict(row)
        order.append(node_key)

    missing_parents = sorted(
        {
            node["ParentKey"]
            for node in nodes.values()
            if node["ParentKey"] and node["ParentKey"] not in nodes
        }
    )
    children = {key: [] for key in nodes}
    for key in order:
        parent = nodes[key]["ParentKey"]
        if parent in children:
            children[parent].append(key)

    # Iterative color DFS; report a cycle without recursion depth limits.
    color = {key: 0 for key in nodes}
    for start in order:
        if color[start]:
            continue
        stack = [(start, False)]
        while stack:
            key, exiting = stack.pop()
            if exiting:
                color[key] = 2
                continue
            if color[key] == 2:
                continue
            if color[key] == 1:
                raise OrganizationStructureError("Organization graph contains a cycle")
            color[key] = 1
            stack.append((key, True))
            parent = nodes[key]["ParentKey"]
            if parent in nodes:
                if color[parent] == 1:
                    raise OrganizationStructureError("Organization graph contains a cycle")
                if color[parent] == 0:
                    stack.append((parent, False))

    return {
        "nodes": nodes,
        "raw_rows": raw_rows,
        "children": children,
        "roots": [key for key in order if not nodes[key]["ParentKey"]],
        "missing_parents": missing_parents,
        "node_count": len(nodes),
    }


def index_employee_codes(rows, source_field):
    """Index rows by an exact textual employee code, retaining duplicate sets."""
    index = {}
    for row in rows:
        code = row.get(source_field) if isinstance(row, dict) else None
        # Numeric IDs are intentionally not coerced: their leading zeroes may
        # already have been lost before reaching this connector.
        if isinstance(code, str) and code.strip():
            index.setdefault(code.strip(), []).append(row)
    return index


def match_employee_report_to_org(employee_rows, organization_rows):
    """Join only ActiveEmployees.employeeCode to organization.EmployeeCode."""
    employees = index_employee_codes(employee_rows, "employeeCode")
    org_by_code = index_employee_codes(organization_rows, "EmployeeCode")
    matches, ambiguous = {}, set()
    for code, employee_matches in employees.items():
        org_matches = org_by_code.get(code, [])
        if len(employee_matches) != 1 or len(org_matches) > 1:
            ambiguous.add(code)
        elif org_matches:
            matches[code] = org_matches
    return {"matches": matches, "ambiguous_codes": ambiguous}


def stale_employee_link_nodes(existing_nodes, current_node_keys, *, complete_snapshot=False):
    """Select absent linked nodes only when a caller attests completeness.

    Completeness is not inferable from a row count. Empty snapshots never clear
    links, even if a caller accidentally sets the complete flag.
    """
    if not complete_snapshot or not current_node_keys:
        return []
    current = set(current_node_keys)
    return sorted(
        node_key for node_key, employee in existing_nodes if node_key not in current and employee
    )


def persist_organization_graph(graph, dry_run=False, *, complete_snapshot=False):
    """Persist a validated graph using Frappe's durable organization tree DocType."""
    from frappe_rahkaran.sync.organization_persistence import (
        persist_organization_graph as persist,
    )

    return persist(graph, dry_run=dry_run, complete_snapshot=complete_snapshot)


def link_organization_employees(graph, dry_run=False):
    """Link occupants by exact textual employeeCode/EmployeeCode values."""
    from frappe_rahkaran.sync.organization_persistence import (
        link_organization_employees as link,
    )

    return link(graph, dry_run=dry_run)


def sync_standard_departments_and_designations(
    graph,
    company,
    dry_run=False,
    *,
    branch_cost_center_mapping=None,
    cost_center_code_pattern=None,
):
    """Upsert verified Rahkaran units and JobTitle values into standard HR doctypes."""
    from frappe_rahkaran.sync.organization_persistence import (
        sync_standard_departments_and_designations as sync_standard,
    )

    return sync_standard(
        graph,
        company,
        dry_run=dry_run,
        branch_cost_center_mapping=branch_cost_center_mapping,
        cost_center_code_pattern=cost_center_code_pattern,
    )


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
    """Apply verified standard HR links to existing Employees."""
    from frappe_rahkaran.sync.organization_persistence import (
        sync_employee_organization as sync_employees,
    )

    return sync_employees(
        graph,
        company,
        department_map,
        designation_map,
        dry_run=dry_run,
        employee_grade_map=employee_grade_map,
        employee_group_map=employee_group_map,
        branch_map=branch_map,
        cost_center_map=cost_center_map,
        complete_snapshot=complete_snapshot,
    )


def sync_employment_types(rows, dry_run=False, **field_mapping):
    """Upsert verified employment type values from the ActiveEmployees report."""
    from frappe_rahkaran.sync.organization_persistence import (
        sync_employment_types as sync_types,
    )

    return sync_types(rows, dry_run=dry_run, **field_mapping)
