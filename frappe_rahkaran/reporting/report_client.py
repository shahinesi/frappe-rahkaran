import math

import frappe
from frappe import _

from frappe_rahkaran.client.exceptions import ResponseError
from frappe_rahkaran.client.http_client import REPORTING_PATH, request_json
from frappe_rahkaran.rahkaran.doctype.rahkaran_settings.rahkaran_settings import (
	validate_report_path,
)

MAX_SECTIONS = 50
MAX_COLUMNS = 100
MAX_ROWS_PER_SECTION = 20_000


def _record(value):
	return isinstance(value, dict)


def _assert_finite_numbers(value):
	if isinstance(value, float) and not math.isfinite(value):
		raise ResponseError(_("Rahkaran report contains an invalid numeric value."))
	if isinstance(value, dict):
		for child in value.values():
			_assert_finite_numbers(child)
	elif isinstance(value, list):
		for child in value:
			_assert_finite_numbers(child)


def read_report(path):
	"""Read and validate ExportReportToJson sections without inferring their schema."""
	path = validate_report_path(path)
	settings = frappe.get_single("Rahkaran Settings")
	payload = request_json(
		"POST",
		REPORTING_PATH,
		{"reportPath": path},
		timeout=int(settings.report_timeout_seconds or 30),
	)
	max_rows = min(int(settings.max_rows or MAX_ROWS_PER_SECTION), MAX_ROWS_PER_SECTION)
	if not isinstance(payload, list) or not payload or len(payload) > MAX_SECTIONS:
		raise ResponseError(_("Rahkaran report section structure is invalid."))
	sections = []
	for item in payload:
		if not _record(item):
			raise ResponseError(_("Rahkaran report section structure is invalid."))
		title, headers, rows = item.get("Title"), item.get("Headers"), item.get("Rows")
		if (
			not isinstance(title, str)
			or not title.strip()
			or len(title) > 128
			or not _record(headers)
			or not isinstance(rows, list)
			or len(rows) > max_rows
		):
			raise ResponseError(_("Rahkaran report section structure is invalid."))
		if (
			not headers
			or len(headers) > MAX_COLUMNS
			or any(not isinstance(name, str) or not name or len(name) > 128 for name in headers)
		):
			raise ResponseError(_("Rahkaran report columns are invalid."))
		columns = [
			{"name": name, "label": label if isinstance(label, str) and label else name}
			for name, label in headers.items()
		]
		validated_rows = []
		for row in rows:
			if not _record(row) or set(row) - set(headers):
				raise ResponseError(_("Rahkaran report rows are invalid."))
			_assert_finite_numbers(row)
			validated_rows.append(row)
		sections.append({"title": title.strip(), "columns": columns, "rows": validated_rows})
	return sections


def inspect_report(path):
	"""Return safe report metadata and NodeType cardinality, never report row values."""
	result = []
	for section in read_report(path):
		item = {
			"title": section["title"],
			"columns": section["columns"],
			"total_rows": len(section["rows"]),
		}
		if "NodeType" in {column["name"] for column in section["columns"]}:
			values = {
				str(row.get("NodeType")).strip()
				for row in section["rows"]
				if isinstance(row.get("NodeType"), (str, int, float, bool))
				and str(row.get("NodeType")).strip()
			}
			# NodeType is report data. Until exact enum values have been reviewed
			# and allowlisted, expose only the distinct count, never the values.
			item["node_type_distinct_count"] = len(values)
		result.append(item)
	return result
