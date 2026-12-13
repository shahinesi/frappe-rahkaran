import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint


class RahkaranSettings(Document):
	def validate(self):
		self.sync_interval_minutes = max(5, min(cint(self.sync_interval_minutes or 60), 1440))
		self.max_rows = max(1, min(cint(self.max_rows or 5000), 50000))
		if self.field_mapping:
			try:
				mapping = json.loads(self.field_mapping)
			except (TypeError, json.JSONDecodeError):
				frappe.throw(_("Field Mapping must contain valid JSON."))
			if not isinstance(mapping, dict):
				frappe.throw(_("Field Mapping must be a JSON object."))
		if self.value_mapping:
			try:
				value_mapping = json.loads(self.value_mapping)
			except (TypeError, json.JSONDecodeError):
				frappe.throw(_("Value Mapping must contain valid JSON."))
			if not isinstance(value_mapping, dict):
				frappe.throw(_("Value Mapping must be a JSON object."))
		if self.default_company and not frappe.db.exists("Company", self.default_company):
			frappe.throw(_("Default Company must link to an existing Company."))
