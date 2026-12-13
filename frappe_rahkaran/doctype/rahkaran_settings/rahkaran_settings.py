import json
import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from frappe_rahkaran.client.http_client import validate_base_url


class RahkaranSettings(Document):
    def validate(self):
        self.base_url = validate_base_url(self.base_url)
        self.sync_interval_minutes = max(5, min(cint(self.sync_interval_minutes or 60), 1440))
        if (
            not re.fullmatch(r"[A-Za-z0-9.-]+", self.email_domain or "")
            or ".." in self.email_domain
        ):
            frappe.throw(_("New User Email Domain is invalid."))
        if self.employee_field_mapping:
            try:
                mapping = json.loads(self.employee_field_mapping)
            except (TypeError, ValueError):
                frappe.throw(_("Employee field mapping must contain valid JSON."))
            if not isinstance(mapping, dict):
                frappe.throw(_("Employee field mapping must be a JSON object."))
        if self.default_company and not frappe.db.exists("Company", self.default_company):
            frappe.throw(_("Default Company must link to an existing Company."))

    def on_update(self):
        from frappe_rahkaran.auth.session_manager import invalidate

        invalidate()
