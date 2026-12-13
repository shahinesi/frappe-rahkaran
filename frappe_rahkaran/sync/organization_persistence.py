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
