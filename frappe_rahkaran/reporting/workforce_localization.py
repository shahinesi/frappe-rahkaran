"""Localize the approved, non-standard workforce dashboard copy."""

import json

import frappe

from frappe_rahkaran.reporting.workforce_chart import WORKBOOK_TITLE, refresh_workforce_query

CHART_TITLES = {
    "Active Employees": "کارکنان فعال",
    "New Hires": "استخدام‌های جدید",
    "Employee Exits": "خروج کارکنان",
    "Active Employees, New Hires and Exits by Month": "کارکنان فعال، استخدام‌ها و خروج‌ها به تفکیک ماه",
    "Employees by Department": "کارکنان به تفکیک واحد سازمانی",
    "Employees by Designation": "کارکنان به تفکیک عنوان شغلی",
    "Exits by Department (This FY)": "خروج کارکنان به تفکیک واحد در سال مالی جاری",
    "New Hires and Exits (This FY)": "استخدام‌ها و خروج‌ها در سال مالی جاری",
}
LABELS = {
    **CHART_TITLES,
    "New Hires (This FY)": "استخدام‌های جدید در سال مالی جاری",
    "Employee Exits (This FY)": "خروج کارکنان در سال مالی جاری",
    "since FY start": "از آغاز سال مالی",
    "vs last FY": "در مقایسه با سال مالی قبل",
    "At Fiscal Year Start": "در آغاز سال مالی",
    "Employees": "کارکنان",
    "New Hires": "استخدام‌های جدید",
    "Exits": "خروج‌ها",
    "Month": "ماه",
    "Department": "واحد سازمانی",
    "Designation": "عنوان شغلی",
    "Employee": "کارمند",
    "Name": "نام",
    "Type": "نوع",
    "Date": "تاریخ",
    "Average": "میانگین",
}


def _localized_config(value, parent=None):
    if isinstance(value, list):
        return [_localized_config(item, parent) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        display_key = key in ("measure_name", "dimension_name", "axis_label", "label")
        if key == "column_name" and parent == "column":
            display_key = True  # order_by refers to a generated display alias
        result[key] = LABELS.get(item, item) if display_key and isinstance(item, str) else _localized_config(item, key)
    return result


def positive_exit_series(config):
    """Keep exits as counts rather than negative values in the monthly chart."""
    for series in (config.get("y_axis") or {}).get("series") or []:
        measure = series.get("measure") or {}
        expression = measure.get("expression") or {}
        if expression.get("type") == "expression" and expression.get("expression") == "0 - sum(left)":
            expression["expression"] = "sum(left)"
            return True
    return False


def fix_workforce_exit_series():
    """Repair only the approved custom chart, leaving standard Insights intact."""
    workbook = frappe.db.get_value("Insights Workbook", {"title": WORKBOOK_TITLE}, "name")
    if not workbook or frappe.db.get_value("Insights Workbook", workbook, "is_standard"):
        return
    charts = frappe.get_all(
        "Insights Chart v3",
        filters={"workbook": workbook, "is_standard": 0,
                 "title": ["in", ["Active Employees, New Hires and Exits by Month",
                                   CHART_TITLES["Active Employees, New Hires and Exits by Month"]]]},
        pluck="name",
    )
    if len(charts) != 1:
        return
    chart = frappe.get_doc("Insights Chart v3", charts[0])
    config = json.loads(chart.config or "{}")
    if positive_exit_series(config):
        chart.config = json.dumps(config, ensure_ascii=False)
        chart.save(ignore_permissions=True)


def configure_workforce_localization():
    """Update only the approved custom copy; never edit standard Insights records."""
    frappe.only_for("System Manager")
    workbook = frappe.db.get_value("Insights Workbook", {"title": WORKBOOK_TITLE}, "name")
    if not workbook or frappe.db.get_value("Insights Workbook", workbook, "is_standard"):
        raise ValueError("A custom Rahkaran Workforce workbook is required")
    dashboards = frappe.get_all(
        "Insights Dashboard v3", filters={"workbook": workbook, "is_standard": 0}, fields=["name"]
    )
    if len(dashboards) != 1:
        raise ValueError("The custom workforce dashboard is missing or ambiguous")
    _backfill_exit_days()
    refresh_workforce_query()
    _localize_movement_queries(workbook)
    _configure_exit_totals(workbook, dashboards[0].name)
    _configure_department_labels(workbook, dashboards[0].name)
    charts = frappe.get_all(
        "Insights Chart v3", filters={"workbook": workbook, "is_standard": 0}, fields=["name"]
    )
    for row in charts:
        chart = frappe.get_doc("Insights Chart v3", row.name)
        if chart.title in ("Active Employees, New Hires and Exits by Month",
                           CHART_TITLES["Active Employees, New Hires and Exits by Month"]):
            config = json.loads(chart.config or "{}")
            positive_exit_series(config)
            chart.config = json.dumps(config, ensure_ascii=False)
        chart.title = CHART_TITLES.get(chart.title, chart.title)
        chart.config = json.dumps(_localized_config(json.loads(chart.config or "{}")), ensure_ascii=False)
        chart.save(ignore_permissions=True)
    dashboard = frappe.get_doc("Insights Dashboard v3", dashboards[0].name)
    items = json.loads(dashboard.items or "[]")
    for item in items:
        if item.get("type") == "filter" and item.get("filter_name") == "Company":
            item["filter_name"] = "شرکت"
    dashboard.title = "منابع انسانی"
    dashboard.items = json.dumps(items, ensure_ascii=False)
    dashboard.save(ignore_permissions=True)
    link_workforce_dashboard()
    return dashboard.name


def _configure_department_labels(workbook, dashboard_name):
    """Keep the donut's small remainder bucket readable in the custom copy."""
    title = "کارکنان به تفکیک واحد با سایر"
    names = frappe.get_all(
        "Insights Query v3", filters={"workbook": workbook, "title": title}, pluck="name"
    )
    if len(names) > 1:
        raise ValueError("The workforce department query is ambiguous")
    query = frappe.get_doc("Insights Query v3", names[0]) if names else frappe.new_doc("Insights Query v3")
    query.title = title
    query.workbook = workbook
    query.use_live_connection = 1
    query.is_builder_query = 0
    query.is_script_query = 0
    query.is_native_query = 1
    sql = """
WITH employed AS (
    SELECT e.name, e.employee_name, e.designation, e.date_of_joining, e.company,
           COALESCE(d.department_name, 'نامشخص') AS department_name
    FROM `tabEmployee` e LEFT JOIN `tabDepartment` d ON d.name = e.department
    WHERE e.status NOT IN ('Inactive', 'Suspended') AND e.date_of_joining <= CURRENT_DATE
      AND (e.relieving_date IS NULL OR e.relieving_date >= CURRENT_DATE)
), ranked AS (
    SELECT company, department_name,
           ROW_NUMBER() OVER (PARTITION BY company ORDER BY COUNT(*) DESC, department_name) AS position
    FROM employed GROUP BY company, department_name
)
SELECT e.name, e.employee_name, e.designation, e.date_of_joining, e.company,
       CASE WHEN r.position <= 5 THEN e.department_name ELSE 'سایر' END AS department_name
FROM employed e JOIN ranked r ON r.company = e.company AND r.department_name = e.department_name
""".strip()
    query.operations = json.dumps([{"type": "sql", "data_source": "Site DB", "raw_sql": sql}],
                                  ensure_ascii=False)
    query.save(ignore_permissions=True)
    query.execute(force=True, page_size=1, import_if_not_exists=False)
    charts = frappe.get_all(
        "Insights Chart v3", filters={"workbook": workbook, "is_standard": 0,
                                     "title": ["in", ["Employees by Department", CHART_TITLES["Employees by Department"]]]},
        pluck="name",
    )
    if len(charts) != 1:
        raise ValueError("The custom department chart is missing or ambiguous")
    chart = frappe.get_doc("Insights Chart v3", charts[0])
    chart.query = query.name
    chart.save(ignore_permissions=True)
    dashboard = frappe.get_doc("Insights Dashboard v3", dashboard_name)
    items = json.loads(dashboard.items or "[]")
    for item in items:
        if item.get("type") == "filter" and chart.name in (item.get("links") or {}):
            item["links"][chart.name] = f"`{query.name}`.`company`"
    dashboard.items = json.dumps(items, ensure_ascii=False)
    dashboard.save(ignore_permissions=True)


def _exit_totals_sql():
    sql = """
SELECT e.name, e.employee_name, COALESCE(d.department_name, 'نامشخص') AS department_name,
       e.designation, e.date_of_joining, e.relieving_date, e.company, 1 AS exit_count
FROM `tabEmployee` e
LEFT JOIN `tabDepartment` d ON d.name = e.department
WHERE e.relieving_date IS NOT NULL
UNION ALL
SELECT NULL, NULL, COALESCE(NULLIF(j.department_name, ''), 'نامشخص'), NULL, NULL, j.day,
       JSON_UNQUOTE(JSON_EXTRACT(h.history, '$.company')), j.exit_count
FROM (
    SELECT exit_history_json AS history FROM `tabRahkaran Sync Log`
    WHERE dry_run = 0 AND status IN ('Success', 'No Changes', 'Partial Success')
      AND exit_history_json IS NOT NULL AND exit_history_json != ''
    ORDER BY creation DESC LIMIT 1
) h
CROSS JOIN JSON_TABLE(h.history, '$.not_in_employee_departments[*]' COLUMNS(
    day DATE PATH '$.day', department_name VARCHAR(255) PATH '$.department_title',
    exit_count INT PATH '$.count')) j
UNION ALL
SELECT NULL, NULL, 'نامشخص', NULL, NULL, j.day,
       JSON_UNQUOTE(JSON_EXTRACT(h.history, '$.company')),
       CAST(JSON_UNQUOTE(JSON_EXTRACT(h.history,
           CONCAT('$.not_in_employee_days."', j.day, '"'))) AS UNSIGNED)
FROM (
    SELECT exit_history_json AS history FROM `tabRahkaran Sync Log`
    WHERE dry_run = 0 AND status IN ('Success', 'No Changes', 'Partial Success')
      AND exit_history_json IS NOT NULL AND exit_history_json != ''
    ORDER BY creation DESC LIMIT 1
) h
CROSS JOIN JSON_TABLE(JSON_KEYS(JSON_EXTRACT(h.history, '$.not_in_employee_days')),
                      '$[*]' COLUMNS(day DATE PATH '$')) j
WHERE JSON_CONTAINS_PATH(h.history, 'one', '$.not_in_employee_departments') = 0
""".strip()
    # Insights' localized calendar can start a year in Farvardin. ERPNext's
    # configured Fiscal Year is authoritative for this particular card.
    sql = f"""
SELECT x.* FROM ({sql}) x
WHERE x.relieving_date <= CURRENT_DATE AND EXISTS (
    SELECT 1 FROM `tabFiscal Year` fy
    WHERE fy.disabled = 0 AND CURRENT_DATE BETWEEN fy.year_start_date AND fy.year_end_date
      AND x.relieving_date BETWEEN fy.year_start_date AND fy.year_end_date
      AND (NOT EXISTS (SELECT 1 FROM `tabFiscal Year Company` fc
                       WHERE fc.parent = fy.name AND fc.parenttype = 'Fiscal Year')
           OR EXISTS (SELECT 1 FROM `tabFiscal Year Company` fc
                      WHERE fc.parent = fy.name AND fc.parenttype = 'Fiscal Year'
                        AND fc.company = x.company))
)
""".strip()
    return sql


def _configure_exit_totals(workbook, dashboard_name):
    """Include aggregate-only source exits without inventing Employee records."""
    title = "خروج‌های ثبت‌شده و تاریخی"
    names = frappe.get_all(
        "Insights Query v3", filters={"workbook": workbook, "title": title}, pluck="name"
    )
    if len(names) > 1:
        raise ValueError("The workforce exit query is ambiguous")
    query = frappe.get_doc("Insights Query v3", names[0]) if names else frappe.new_doc("Insights Query v3")
    query.title = title
    query.workbook = workbook
    query.use_live_connection = 1
    query.is_builder_query = 0
    query.is_script_query = 0
    query.is_native_query = 1
    sql = _exit_totals_sql()
    query.operations = json.dumps([{"type": "sql", "data_source": "Site DB", "raw_sql": sql}],
                                  ensure_ascii=False)
    query.save(ignore_permissions=True)
    query.execute(force=True, page_size=1, import_if_not_exists=False)
    dashboard = frappe.get_doc("Insights Dashboard v3", dashboard_name)
    items = json.loads(dashboard.items or "[]")
    titles = {
        "Employee Exits": "number",
        CHART_TITLES["Employee Exits"]: "number",
        "Exits by Department (This FY)": "department",
        CHART_TITLES["Exits by Department (This FY)"]: "department",
    }
    for chart in frappe.get_all("Insights Chart v3", filters={"workbook": workbook, "is_standard": 0},
                                fields=["name", "title"]):
        kind = titles.get(chart.title)
        if not kind:
            continue
        doc = frappe.get_doc("Insights Chart v3", chart.name)
        config = json.loads(doc.config or "{}")
        measure = config["number_columns"][0] if kind == "number" else config["y_axis"]["series"][0]["measure"]
        measure.update({"aggregation": "sum", "column_name": "exit_count"})
        if kind == "number":
            # The query already applies ERPNext's fiscal year. A second
            # Insights calendar window would apply a different year boundary.
            config.pop("window", None)
            for options in config.get("number_column_options") or []:
                options.pop("comparison", None)
        doc.query = query.name
        doc.config = json.dumps(config, ensure_ascii=False)
        doc.save(ignore_permissions=True)
        for item in items:
            if item.get("type") == "filter" and chart.name in (item.get("links") or {}):
                item["links"][chart.name] = f"`{query.name}`.`company`"
    dashboard.items = json.dumps(items, ensure_ascii=False)
    dashboard.save(ignore_permissions=True)


def refresh_exit_department_query():
    """Update only the existing custom exit query after an app migration."""
    workbook = frappe.db.get_value("Insights Workbook", {"title": WORKBOOK_TITLE}, ["name", "is_standard"], as_dict=True)
    if not workbook or workbook.is_standard:
        return
    names = frappe.get_all("Insights Query v3", filters={
        "workbook": workbook.name, "title": "خروج‌های ثبت‌شده و تاریخی"
    }, pluck="name")
    if len(names) != 1:
        return
    query = frappe.get_doc("Insights Query v3", names[0])
    operations = json.dumps([{"type": "sql", "data_source": "Site DB", "raw_sql": _exit_totals_sql()}], ensure_ascii=False)
    if query.operations == operations:
        return
    query.operations = operations
    query.save(ignore_permissions=True)
    query.execute(force=True, page_size=1, import_if_not_exists=False)


def _localize_movement_queries(workbook):
    """Translate display values only in the approved dashboard's query copy."""
    for query in frappe.get_all(
        "Insights Query v3", filters={"workbook": workbook}, fields=["name"]
    ):
        doc = frappe.get_doc("Insights Query v3", query.name)
        operations = json.loads(doc.operations or "[]")
        changed = False
        for operation in operations:
            if operation.get("type") != "mutate" or operation.get("new_name") != "movement":
                continue
            expression = operation.get("expression") or {}
            for source, translation in (("Joined", "استخدام"), ("Left", "خروج")):
                if expression.get("expression") == f"ibis.literal('{source}')":
                    expression["expression"] = f"ibis.literal('{translation}')"
                    changed = True
        if changed:
            doc.operations = json.dumps(operations, ensure_ascii=False)
            doc.execute(force=True, page_size=1, import_if_not_exists=False)
            doc.save(ignore_permissions=True)


def _backfill_exit_days():
    """Enrich an existing aggregate only when the live snapshot agrees with it."""
    from frappe_rahkaran.sync.exit_history import collect_exit_history, serialize_exit_history
    from frappe_rahkaran.sync.mappings import EMPLOYEE_REPORT_MAPPING_DEFAULTS
    from frappe_rahkaran.sync.service import _json_values, _mapping, _read_section, _setting

    log_name = frappe.db.get_value(
        "Rahkaran Sync Log",
        {"dry_run": 0, "status": ["in", ["Success", "No Changes", "Partial Success"]],
         "exit_history_json": ["is", "set"]},
        "name", order_by="creation desc",
    )
    if not log_name:
        raise ValueError("A successful source snapshot is required")
    previous = json.loads(frappe.db.get_value("Rahkaran Sync Log", log_name, "exit_history_json"))
    if "not_in_employee_departments" in previous:
        return
    settings = frappe.get_single("Rahkaran Settings")
    section = _read_section(settings, "employee")
    mapping = _mapping(settings, "employee", set(EMPLOYEE_REPORT_MAPPING_DEFAULTS), section["columns"],
                       required=("employee_id", "employee_status"))
    current = collect_exit_history(
        settings, section, mapping,
        _json_values(_setting(settings, "inactive_status_values"), frappe._("Inactive Status Values")),
    )
    if any(previous.get(k) != current.get(k) for k in ("company", "months", "not_in_employee",
                                                        "invalid_dates", "date_mismatches")):
        raise ValueError("Source exit totals changed; run the normal sync before refreshing the dashboard")
    frappe.db.set_value("Rahkaran Sync Log", log_name, "exit_history_json",
                        serialize_exit_history(current), update_modified=False)


def workforce_dashboard_onload(doc, method=None):
    """Render the approved custom copy at the existing Desk dashboard route."""
    if doc.name != "Human Resource":
        return
    workbook = frappe.db.get_value("Insights Workbook", {"title": WORKBOOK_TITLE}, "name")
    if not workbook or frappe.db.get_value("Insights Workbook", workbook, "is_standard"):
        return
    dashboards = frappe.get_all(
        "Insights Dashboard v3",
        filters={"workbook": workbook, "is_standard": 0, "title": "منابع انسانی"},
        pluck="name",
    )
    if len(dashboards) == 1:
        doc.set_onload("island", {"name": "insights.dashboard", "props": {"dashboard": dashboards[0]}})


def link_workforce_dashboard():
    """Point the Desk's Insights link at the approved copy, preserving standard content."""
    workbook = frappe.db.get_value("Insights Workbook", {"title": WORKBOOK_TITLE}, "name")
    if not workbook or frappe.db.get_value("Insights Workbook", workbook, "is_standard"):
        return
    dashboards = frappe.get_all(
        "Insights Dashboard v3",
        filters={"workbook": workbook, "is_standard": 0, "title": "منابع انسانی"},
        pluck="name",
    )
    if len(dashboards) != 1:
        return
    current = frappe.db.get_value("Dashboard", "Human Resource", "insights_dashboard")
    if current in ("human-resource", dashboards[0]):
        frappe.db.set_value("Dashboard", "Human Resource", "insights_dashboard", dashboards[0],
                            update_modified=False)
