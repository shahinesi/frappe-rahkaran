"""Opt-in Insights copy for the existing workforce chart.

Standard Insights workbooks are immutable. Never alter the shipped workbook.
"""

import json

SOURCE_WORKBOOK = "human-resource"
SOURCE_QUERY = "human-resource-workforce-by-month"
SOURCE_CHART = "human-resource-headcount-joins-exits-by-month"
WORKBOOK_TITLE = "Rahkaran Workforce"


def workforce_sql():
    numbers = " UNION ALL ".join(f"SELECT {n} AS n" for n in range(12))
    return f"""
SELECT m.period, e.name, e.employee_name,
       COALESCE(d.department_name, 'Not Set') AS department_name,
       e.designation, e.date_of_joining, e.relieving_date, e.company,
       CASE WHEN e.date_of_joining BETWEEN m.period AND LAST_DAY(m.period)
            THEN 1 ELSE 0 END AS joined,
       CASE WHEN e.relieving_date BETWEEN m.period AND LAST_DAY(m.period)
            THEN 1 ELSE 0 END AS `left`,
       CASE WHEN e.status NOT IN ('Inactive', 'Suspended')
                  AND e.date_of_joining <= LAST_DAY(m.period)
                  AND (e.relieving_date IS NULL OR e.relieving_date >= LAST_DAY(m.period))
            THEN 1 ELSE 0 END AS employed
FROM (
    SELECT TIMESTAMPADD(MONTH, -n, CAST(DATE_FORMAT(CURRENT_DATE, '%Y-%m-01') AS DATE)) AS period
    FROM ({numbers}) numbers
) m
CROSS JOIN `tabEmployee` e
LEFT JOIN `tabDepartment` d ON d.name = e.department
WHERE e.date_of_joining BETWEEN m.period AND LAST_DAY(m.period)
   OR e.relieving_date BETWEEN m.period AND LAST_DAY(m.period)
   OR (e.status NOT IN ('Inactive', 'Suspended')
       AND e.date_of_joining <= LAST_DAY(m.period)
       AND (e.relieving_date IS NULL OR e.relieving_date >= LAST_DAY(m.period)))
UNION ALL
SELECT m.period, NULL AS name, NULL AS employee_name, NULL AS department_name,
       NULL AS designation, NULL AS date_of_joining, NULL AS relieving_date,
       JSON_UNQUOTE(JSON_EXTRACT(h.history, '$.company')) AS company,
       0 AS joined,
       COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(h.history,
           CONCAT('$.not_in_employee."', DATE_FORMAT(m.period, '%Y-%m'), '"'))) AS UNSIGNED), 0)
           AS `left`,
       0 AS employed
FROM (
    SELECT TIMESTAMPADD(MONTH, -n, CAST(DATE_FORMAT(CURRENT_DATE, '%Y-%m-01') AS DATE)) AS period
    FROM ({numbers}) numbers
) m
CROSS JOIN (
    SELECT exit_history_json AS history FROM `tabRahkaran Sync Log`
    WHERE dry_run = 0 AND status IN ('Success', 'No Changes', 'Partial Success')
      AND exit_history_json IS NOT NULL AND exit_history_json != ''
    ORDER BY creation DESC LIMIT 1
) h
WHERE COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(h.history,
      CONCAT('$.not_in_employee."', DATE_FORMAT(m.period, '%Y-%m'), '"'))) AS UNSIGNED), 0) > 0
""".strip()


def install_workforce_chart():
    """Create a user-owned Insights copy after the administrator approves it."""
    import frappe
    from insights.insights.doctype.insights_workbook.insights_workbook import import_workbook

    frappe.only_for("System Manager")
    if not frappe.db.exists("DocType", "Insights Workbook"):
        raise ValueError("Insights is not installed")
    if frappe.db.exists("Insights Workbook", {"title": WORKBOOK_TITLE}):
        raise ValueError("The Rahkaran Workforce workbook already exists")
    source = frappe.get_doc("Insights Workbook", SOURCE_WORKBOOK)
    if not source.is_standard or not frappe.db.exists("Insights Chart v3", SOURCE_CHART):
        raise ValueError("The standard workforce chart was not found")
    if not frappe.db.get_value("Insights Chart v3", SOURCE_CHART, "query") == SOURCE_QUERY:
        raise ValueError("The standard chart has a different query")
    contents = source.export()
    contents["title"] = WORKBOOK_TITLE
    result = import_workbook(contents)
    query = frappe.get_doc("Insights Query v3", result["names"][SOURCE_QUERY])
    query.is_builder_query = 0
    query.is_script_query = 0
    query.is_native_query = 1
    query.operations = json.dumps(
        [{"type": "sql", "data_source": "Site DB", "raw_sql": workforce_sql()}]
    )
    query.execute(force=True, page_size=1, import_if_not_exists=False)
    query.save(ignore_permissions=True)
    return {"workbook": result["workbook"], "chart": result["names"][SOURCE_CHART]}
