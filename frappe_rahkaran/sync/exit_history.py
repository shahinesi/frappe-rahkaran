"""Monthly exit counts for people without a recorded Employee exit.

The status report is authoritative for exits, but does not supply a verified
joining date. Do not manufacture Employee documents to represent those exits.
Only aggregate counts are retained in the sync log.
"""

import json
from collections import Counter
from datetime import datetime

from frappe_rahkaran.sync.dates import parse_report_date


def _exit_date(value):
    if isinstance(value, str) and "T" in value:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    return parse_report_date(value)


def build_exit_history(rows, mapping, inactive_values, recorded, company, recorded_numbers=None):
    """Return a snapshot of exits not already represented by Employee dates.

    recorded maps external IDs to sets of ISO relieving dates. Duplicate source
    IDs make the snapshot unsafe, so the caller must retain the previous one.
    """
    if not company or not all(
        mapping.get(k) for k in ("employee_id", "employee_status", "inactive_date")
    ):
        raise ValueError("Exit history requires company and explicit source mappings")
    seen, months, additional = set(), Counter(), Counter()
    days, additional_days = Counter(), Counter()
    department_days = Counter()
    recorded_numbers = recorded_numbers or {}
    source_numbers = (
        Counter(str(row.get(mapping["employee_number"]) or "").strip() for row in rows)
        if mapping.get("employee_number")
        else Counter()
    )
    invalid = mismatches = 0
    for row in rows:
        raw_id = row.get(mapping["employee_id"])
        key = str(raw_id).strip() if raw_id is not None else ""
        if not key or key in seen:
            raise ValueError("Exit history has missing or duplicate source IDs")
        seen.add(key)
        status = str(row.get(mapping["employee_status"]) or "").strip().casefold()
        if status not in inactive_values:
            continue
        try:
            exit_date = _exit_date(row.get(mapping["inactive_date"]))
        except (TypeError, ValueError):
            exit_date = None
        if not exit_date:
            invalid += 1
            continue
        number = str(row.get(mapping.get("employee_number")) or "").strip()
        dates = recorded.get(key, set())
        if not dates and number and source_numbers[number] == 1:
            dates = recorded_numbers.get(number, set())
        if dates and exit_date not in dates:
            mismatches += 1
        months[exit_date[:7]] += 1
        days[exit_date] += 1
        if not dates:
            additional[exit_date[:7]] += 1
            additional_days[exit_date] += 1
            department_id = row.get(mapping.get("department_id"))
            department_title = row.get(mapping.get("department_name"))
            department_days[(
                exit_date,
                str(department_id).strip() if department_id is not None else "",
                str(department_title).strip() if department_title is not None else "",
            )] += 1
    title_ids = {}
    for _, department_id, title in department_days:
        if title:
            title_ids.setdefault(title, set()).add(department_id)
    department_counts = [
        {
            "day": day,
            "department_id": department_id,
            "department_title": (
                f"{title} [{department_id}]" if title and len(title_ids[title]) > 1 and department_id
                else title or (f"کد واحد {department_id}" if department_id else None)
            ),
            "count": count,
        }
        for (day, department_id, title), count in sorted(department_days.items())
    ]
    return {
        "company": company,
        "months": dict(sorted(months.items())),
        "not_in_employee": dict(sorted(additional.items())),
        "days": dict(sorted(days.items())),
        "not_in_employee_days": dict(sorted(additional_days.items())),
        "not_in_employee_departments": department_counts,
        "invalid_dates": invalid,
        "date_mismatches": mismatches,
    }


def collect_exit_history(settings, section, mapping, inactive_values):
    import frappe

    # These source IDs belong to the status report, not the organization
    # report's DepartmentCode namespace. Use them only for exit aggregation.
    mapping = dict(mapping)
    available = {c.get("name") for c in section["columns"] if isinstance(c, dict)}
    for target, source in (("department_id", "departmentId"), ("department_name", "departmentTitle")):
        if target not in mapping and source in available:
            mapping[target] = source

    company = settings.get("default_company")
    records = frappe.get_all(
        "Employee",
        filters={"company": company},
        fields=["custom_rahkaran_employee_id", "employee_number", "relieving_date"],
        limit_page_length=0,
    )
    recorded, numbers, number_counts = (
        {},
        {},
        Counter(str(record.get("employee_number") or "").strip() for record in records),
    )
    for record in records:
        key = record.get("custom_rahkaran_employee_id")
        if key and record.get("relieving_date"):
            recorded.setdefault(str(key), set()).add(parse_report_date(record["relieving_date"]))
        number = str(record.get("employee_number") or "").strip()
        if number and number_counts[number] == 1 and record.get("relieving_date"):
            numbers[number] = {parse_report_date(record["relieving_date"])}
    return build_exit_history(section["rows"], mapping, inactive_values, recorded, company, numbers)


def serialize_exit_history(history):
    return json.dumps(history, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
