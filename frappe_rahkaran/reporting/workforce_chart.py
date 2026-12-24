"""Opt-in Insights copy for the existing workforce chart.

Standard Insights workbooks are immutable. Never alter the shipped workbook.
"""

import json

SOURCE_WORKBOOK = "human-resource"
SOURCE_QUERY = "human-resource-workforce-by-month"
SOURCE_CHART = "human-resource-headcount-joins-exits-by-month"
WORKBOOK_TITLE = "Rahkaran Workforce"


def workforce_sql():
    # Generate canonical Gregorian boundaries with the same calendar library
    # used by the sync. Gregorian month subtraction cannot shift Jalali months.
    from datetime import date

    from jalaali import Jalaali

    starts = []
    for year in range(1200, 1701):
        for month in range(1, 13):
            converted = Jalaali.to_gregorian(year, month, 1)
            starts.append(date(converted["gy"], converted["gm"], converted["gd"]).isoformat())
    calendar = json.dumps(starts, separators=(",", ":"))
    return f"""
WITH calendar AS (
    SELECT j.day AS period
    FROM JSON_TABLE('{calendar}', '$[*]' COLUMNS(day DATE PATH '$')) j
    WHERE j.day <= CURRENT_DATE
    ORDER BY j.day DESC LIMIT 13
), boundaries AS (
    SELECT period, COALESCE(LEAD(period) OVER (ORDER BY period),
                            DATE_ADD(CURRENT_DATE, INTERVAL 1 DAY)) AS end_exclusive
    FROM calendar
), months AS (
    SELECT * FROM boundaries ORDER BY period DESC LIMIT 12
)
SELECT m.period, e.name, e.employee_name,
       COALESCE(d.department_name, 'Not Set') AS department_name,
       e.designation, e.date_of_joining, e.relieving_date, e.company,
       CASE WHEN e.date_of_joining >= m.period AND e.date_of_joining < m.end_exclusive
            THEN 1 ELSE 0 END AS joined,
       CASE WHEN e.relieving_date >= m.period AND e.relieving_date < m.end_exclusive
            THEN 1 ELSE 0 END AS `left`,
       CASE WHEN e.status NOT IN ('Inactive', 'Suspended')
                  AND e.date_of_joining < m.end_exclusive
                  AND (e.relieving_date IS NULL OR e.relieving_date >= DATE_SUB(m.end_exclusive, INTERVAL 1 DAY))
            THEN 1 ELSE 0 END AS employed
FROM months m
CROSS JOIN `tabEmployee` e
LEFT JOIN `tabDepartment` d ON d.name = e.department
WHERE (e.date_of_joining >= m.period AND e.date_of_joining < m.end_exclusive)
   OR (e.relieving_date >= m.period AND e.relieving_date < m.end_exclusive)
   OR (e.status NOT IN ('Inactive', 'Suspended')
       AND e.date_of_joining < m.end_exclusive
       AND (e.relieving_date IS NULL OR e.relieving_date >= DATE_SUB(m.end_exclusive, INTERVAL 1 DAY)))
UNION ALL
SELECT m.period, NULL AS name, NULL AS employee_name, NULL AS department_name,
       NULL AS designation, NULL AS date_of_joining, NULL AS relieving_date,
       JSON_UNQUOTE(JSON_EXTRACT(h.history, '$.company')) AS company,
       0 AS joined,
       CAST(JSON_UNQUOTE(JSON_EXTRACT(h.history,
           CONCAT('$.not_in_employee_days."', j.day, '"'))) AS UNSIGNED) AS `left`,
       0 AS employed
FROM months m
CROSS JOIN (
    SELECT exit_history_json AS history FROM `tabRahkaran Sync Log`
    WHERE dry_run = 0 AND status IN ('Success', 'No Changes', 'Partial Success')
      AND exit_history_json IS NOT NULL AND exit_history_json != ''
    ORDER BY creation DESC LIMIT 1
) h
CROSS JOIN JSON_TABLE(JSON_KEYS(JSON_EXTRACT(h.history, '$.not_in_employee_days')),
                      '$[*]' COLUMNS(day DATE PATH '$')) j
WHERE j.day >= m.period AND j.day < m.end_exclusive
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


def refresh_workforce_query():
    """Update only the explicitly installed, non-standard workforce copy."""
    import frappe

    frappe.only_for("System Manager")
    workbook = frappe.db.get_value("Insights Workbook", {"title": WORKBOOK_TITLE}, "name")
    if not workbook or frappe.db.get_value("Insights Workbook", workbook, "is_standard"):
        raise ValueError("A custom Rahkaran Workforce workbook is required")
    charts = frappe.get_all(
        "Insights Chart v3",
        filters={
            "workbook": workbook,
            "title": ["in", ["Active Employees, New Hires and Exits by Month",
                              "کارکنان فعال، استخدام‌ها و خروج‌ها به تفکیک ماه"]],
        },
        fields=["query", "is_standard"],
    )
    if len(charts) != 1 or charts[0].is_standard:
        raise ValueError("The custom workforce chart is missing or ambiguous")
    query = frappe.get_doc("Insights Query v3", charts[0].query)
    if query.workbook != workbook:
        raise ValueError("The workforce query must belong to the custom workbook")
    query.is_builder_query = 0
    query.is_script_query = 0
    query.is_native_query = 1
    query.operations = json.dumps(
        [{"type": "sql", "data_source": "Site DB", "raw_sql": workforce_sql()}]
    )
    query.execute(force=True, page_size=1, import_if_not_exists=False)
    query.save(ignore_permissions=True)
    return query.name
