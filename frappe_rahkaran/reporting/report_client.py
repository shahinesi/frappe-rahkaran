import math

from frappe import _

from frappe_rahkaran.client.exceptions import RahkaranResponseError
from frappe_rahkaran.client.http_client import request_report

MAX_SECTIONS = 50
MAX_COLUMNS = 100
MAX_ROWS = 20_000


def _assert_json_values(value):
    if isinstance(value, float) and not math.isfinite(value):
        raise RahkaranResponseError(_("Rahkaran report contains an invalid numeric value."))
    if isinstance(value, dict):
        for child in value.values():
            _assert_json_values(child)
    elif isinstance(value, list):
        for child in value:
            _assert_json_values(child)


def read_report(path):
    payload = request_report(path)
    if not isinstance(payload, list) or not payload or len(payload) > MAX_SECTIONS:
        raise RahkaranResponseError(_("Rahkaran report section structure is invalid."))
    sections = []
    for item in payload:
        if not isinstance(item, dict):
            raise RahkaranResponseError(_("Rahkaran report section structure is invalid."))
        title, headers, rows = item.get("Title"), item.get("Headers"), item.get("Rows")
        if (
            not isinstance(title, str)
            or not title.strip()
            or len(title) > 128
            or not isinstance(headers, dict)
            or not isinstance(rows, list)
            or len(rows) > MAX_ROWS
        ):
            raise RahkaranResponseError(_("Rahkaran report section structure is invalid."))
        if (
            not headers
            or len(headers) > MAX_COLUMNS
            or any(not isinstance(key, str) or not key or len(key) > 128 for key in headers)
        ):
            raise RahkaranResponseError(_("Rahkaran report columns are invalid."))
        if any(not isinstance(row, dict) or set(row) - set(headers) for row in rows):
            raise RahkaranResponseError(_("Rahkaran report rows are invalid."))
        for row in rows:
            _assert_json_values(row)
        sections.append(
            {
                "title": title.strip(),
                "columns": [
                    {"name": key, "label": value if isinstance(value, str) and value else key}
                    for key, value in headers.items()
                ],
                "rows": rows,
            }
        )
    return sections


def inspect_report(path):
    return [
        {
            "title": section["title"],
            "columns": section["columns"],
            "total_rows": len(section["rows"]),
        }
        for section in read_report(path)
    ]


def select_section(path, title):
    sections = [section for section in read_report(path) if section["title"] == title]
    if len(sections) != 1:
        raise RahkaranResponseError(_("Selected report section was not found uniquely."))
    return sections[0]
