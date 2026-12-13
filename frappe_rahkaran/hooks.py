app_name = "frappe_rahkaran"
app_title = "Rahkaran Integration"
app_publisher = "Shahin Eskandari"
app_description = "Independent Rahkaran ERP API connector for Frappe and ERPNext"
app_email = ""
app_license = "MIT"

required_apps = ["erpnext"]

fixtures = [
    {
        "dt": "Custom Field",
        "filters": [
            [
                "name",
                "in",
                ["Employee-custom_rahkaran_employee_id", "Issue-custom_rahkaran_employee"],
            ]
        ],
    }
]

permission_query_conditions = {
    "Issue": "frappe_rahkaran.permissions.issue.get_issue_permission_query_conditions",
    "Communication": (
        "frappe_rahkaran.permissions.issue.get_communication_permission_query_conditions"
    ),
}

has_permission = {
    "Issue": "frappe_rahkaran.permissions.issue.has_issue_permission",
    "Communication": "frappe_rahkaran.permissions.issue.has_communication_permission",
}

doc_events = {
    "Employee": {
        "validate": "frappe_rahkaran.organization.validate_reports_to_chain",
        "on_update": "frappe_rahkaran.organization.sync_employee_issue_role",
        "on_trash": "frappe_rahkaran.organization.remove_employee_issue_role",
    },
    "Issue": {
        "before_insert": "frappe_rahkaran.issue.set_issue_employee",
        "before_save": "frappe_rahkaran.issue.protect_issue_ownership",
    },
}

doctype_js = {
    "Rahkaran Settings": "public/js/rahkaran_settings.js",
    "Rahkaran Sync Log": "public/js/rahkaran_sync_log.js",
}

after_install = "frappe_rahkaran.install.after_install"
after_migrate = "frappe_rahkaran.install.after_migrate"

scheduler_events = {
    "cron": {
        "*/5 * * * *": ["frappe_rahkaran.sync.service.sync_if_due"],
    }
}
