import json
import os
import re

import frappe
from frappe import _

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
ALLOWED_MAPPING_FIELDS = {
	"employee_id",
	"employee_name",
	"first_name",
	"last_name",
	"email",
	"employee_number",
	"company",
	"department",
	"designation",
	"gender",
	"date_of_birth",
	"date_of_joining",
	"status",
	"manager_id",
}
ALLOWED_VALUE_MAPPING_FIELDS = {"company", "department", "designation", "gender", "status"}


def get_mapping(settings):
	try:
		mapping = json.loads(settings.field_mapping or "{}")
	except (TypeError, json.JSONDecodeError):
		frappe.throw(_("Field Mapping must contain valid JSON."))
	if not isinstance(mapping, dict) or not {"employee_id", "employee_name"} <= mapping.keys():
		frappe.throw(_("Field Mapping must define employee_id and employee_name."))
	for target, source in mapping.items():
		if target not in ALLOWED_MAPPING_FIELDS or not isinstance(source, str) or not IDENTIFIER_RE.fullmatch(source):
			frappe.throw(_("Invalid source field mapping for {0}.").format(target))
	return mapping


def get_value_mapping(settings):
	try:
		mapping = json.loads(settings.value_mapping or "{}")
	except (TypeError, json.JSONDecodeError):
		frappe.throw(_("Value Mapping must contain valid JSON."))
	if not isinstance(mapping, dict):
		frappe.throw(_("Value Mapping must be a JSON object."))
	for target, values in mapping.items():
		if target not in ALLOWED_VALUE_MAPPING_FIELDS or not isinstance(values, dict):
			frappe.throw(_("Invalid value mapping for {0}.").format(target))
		if any(not isinstance(key, str) or not isinstance(value, str) for key, value in values.items()):
			frappe.throw(_("Value Mapping keys and values must be strings."))
	return mapping


def get_connection_config():
	"""Load credentials from environment or site_config without exposing them to Desk."""
	configured = frappe.conf.get("rahkaran_sql", {}) or {}
	if not isinstance(configured, dict):
		frappe.throw(_("The rahkaran_sql site configuration must be an object."))
	config = {}
	for key in (
		"server",
		"database",
		"username",
		"password",
		"driver",
		"timeout",
		"encrypt",
		"trust_server_certificate",
	):
		env_value = os.environ.get(f"RAHKARAN_SQL_{key.upper()}")
		config[key] = env_value if env_value is not None else configured.get(key)
	missing = [key for key in ("server", "database", "username", "password") if not config.get(key)]
	if missing:
		frappe.throw(_("Rahkaran SQL connection is missing required values: {0}.").format(", ".join(missing)))
	config["driver"] = config.get("driver") or "ODBC Driver 18 for SQL Server"
	try:
		config["timeout"] = max(1, min(int(config.get("timeout") or 10), 60))
	except (TypeError, ValueError):
		frappe.throw(_("SQL timeout must be a whole number between 1 and 60 seconds."))
	return config


def validate_identifier(value, label):
	if not isinstance(value, str) or not IDENTIFIER_RE.fullmatch(value):
		frappe.throw(_("Invalid SQL Server identifier for {0}.").format(label))
	return value


def quote_identifier(value):
	return f"[{validate_identifier(value, 'SQL identifier')}]"


def _odbc_value(value):
	return "{" + str(value).replace("}", "}}") + "}"


def connect():
	config = get_connection_config()
	try:
		import pyodbc
	except ImportError:
		frappe.throw(_("The pyodbc package is not installed in the ERPNext environment."))

	connection_string = ";".join(
		[
			f"DRIVER={_odbc_value(config['driver'])}",
			f"SERVER={_odbc_value(config['server'])}",
			f"DATABASE={_odbc_value(config['database'])}",
			f"UID={_odbc_value(config['username'])}",
			f"PWD={_odbc_value(config['password'])}",
			f"Encrypt={'yes' if str(config.get('encrypt', 'true')).lower() not in ('0', 'false', 'no') else 'no'}",
			f"TrustServerCertificate={'yes' if str(config.get('trust_server_certificate', 'false')).lower() in ('1', 'true', 'yes') else 'no'}",
			"ApplicationIntent=ReadOnly",
		]
	)
	try:
		return pyodbc.connect(connection_string, timeout=config["timeout"], readonly=True)
	except Exception as exc:
		message = str(exc)
		if config.get("password"):
			message = message.replace(str(config["password"]), "[redacted]")
		frappe.throw(_("Could not connect to the configured SQL Server: {0}").format(message[:500]))


def fetch_employee_rows(settings):
	mapping = get_mapping(settings)
	schema_name = validate_identifier(settings.source_schema or "dbo", "view schema")
	view_name = validate_identifier(settings.source_view, "view name")
	schema = quote_identifier(schema_name)
	view = quote_identifier(view_name)
	columns = ", ".join(quote_identifier(source) for source in mapping.values())
	query = f"SELECT TOP (?) {columns} FROM {schema}.{view}"
	connection = connect()
	try:
		cursor = connection.cursor()
		_assert_source_view(cursor, schema_name, view_name)
		cursor.execute(query, int(settings.max_rows or 5000) + 1)
		column_names = [description[0] for description in cursor.description]
		rows = cursor.fetchmany(int(settings.max_rows or 5000) + 1)
		if len(rows) > int(settings.max_rows or 5000):
			frappe.throw(_("Source view exceeds the configured maximum row count."))
		return mapping, [dict(zip(column_names, row, strict=False)) for row in rows]
	finally:
		connection.close()


def test_connection(settings):
	mapping = get_mapping(settings)
	schema_name = validate_identifier(settings.source_schema or "dbo", "view schema")
	view_name = validate_identifier(settings.source_view, "view name")
	schema = quote_identifier(schema_name)
	view = quote_identifier(view_name)
	columns = ", ".join(quote_identifier(source) for source in mapping.values())
	connection = connect()
	try:
		cursor = connection.cursor()
		_assert_source_view(cursor, schema_name, view_name)
		cursor.execute(f"SELECT TOP (0) {columns} FROM {schema}.{view}")
		return len(cursor.description or [])
	finally:
		connection.close()


def _assert_source_view(cursor, schema, view):
	cursor.execute(
		"SELECT 1 FROM sys.views AS v JOIN sys.schemas AS s ON s.schema_id = v.schema_id "
		"WHERE s.name = ? AND v.name = ?",
		schema,
		view,
	)
	if not cursor.fetchone():
		frappe.throw(_("The configured SQL Server object must be a view."))
