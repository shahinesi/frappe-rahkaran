app_name = "frappe_rahkaran"
app_title = "Rahkaran Integration"
app_publisher = "Shahin Eskandari"
app_description = "Rahkaran employee synchronization and secure ERPNext Issue access"
app_email = ""
app_license = "MIT"

required_apps = ["erpnext", "hrms"]

# Register the existing Rahkaran Tree View ordering without changing HRMS's
# saved Tree/Columns preference.
app_include_js = [
    "/assets/frappe_rahkaran/js/rahkaran_organization_tree.js",
    "/assets/frappe_rahkaran/js/workforce_dashboard_typography.js",
]

override_doctype_class = {"HD Ticket": "frappe_rahkaran.helpdesk_participants.ParticipantHDTicket"}

override_whitelisted_methods = {
    "helpdesk.helpdesk.doctype.hd_ticket.api.get_one": (
        "frappe_rahkaran.helpdesk_participants.get_ticket_for_participant"
    ),
    "hrms.hr.page.organizational_chart.organizational_chart.get_children": (
        "frappe_rahkaran.api.get_organizational_chart_children"
    ),
    "hrms.hr.page.organizational_chart.organizational_chart.get_all_nodes": (
        "frappe_rahkaran.api.get_all_organizational_chart_nodes"
    ),
}

fixtures = [
    {
        "dt": "Custom Field",
        "filters": [
            [
                "name",
                "in",
                [
                    "User-custom_rahkaran_managed",
                    "User-custom_rahkaran_disabled_by_sync",
                    "User-custom_rahkaran_mobile_managed",
                    "Department-custom_rahkaran_department_id",
                    "Designation-custom_rahkaran_designation_id",
                    "Employee-custom_rahkaran_employee_id",
                    "Employee-custom_rahkaran_interim_manager",
                    "Employee-custom_rahkaran_mobile_managed",
                    "Employee-custom_rahkaran_gender_managed",
                    "Employee-custom_rahkaran_birth_date_managed",
                    "Employee Grade-custom_rahkaran_job_group_code",
                    "Employee Group-custom_rahkaran_job_class_title",
                    "Employee Group-custom_rahkaran_job_group_code",
                    "Employee Group Table-custom_rahkaran_managed",
                    "Employment Type-custom_rahkaran_employment_type_id",
                    "Issue-custom_rahkaran_employee",
                    "Cost Center-custom_rahkaran_cost_center_id",
                    "Employee-custom_rahkaran_managed_payroll_cost_center",
                    "Department-custom_rahkaran_managed_payroll_cost_center",
                    "Department Approver-custom_rahkaran_managed",
                    "User-custom_rahkaran_managed_approver_roles",
                    "Employee-custom_rahkaran_managed_leave_approver",
                    "Employee-custom_rahkaran_managed_expense_approver",
                    "Employee-custom_rahkaran_managed_shift_request_approver",
                ],
            ]
        ],
    }
]

permission_query_conditions = {
    "Issue": "frappe_rahkaran.permissions.issue.get_issue_permission_query_conditions",
    "Communication": (
        "frappe_rahkaran.permissions.issue.get_communication_permission_query_conditions"
    ),
    "Comment": "frappe_rahkaran.permissions.issue.get_comment_permission_query_conditions",
}

has_permission = {
    "Issue": "frappe_rahkaran.permissions.issue.has_issue_permission",
    "Communication": "frappe_rahkaran.permissions.issue.has_communication_permission",
    "Comment": "frappe_rahkaran.permissions.issue.has_comment_permission",
}

doc_events = {
    "Communication": {
        "after_insert": "frappe_rahkaran.helpdesk_participants.share_ticket_with_recipients",
        "on_update": "frappe_rahkaran.helpdesk_participants.share_ticket_with_recipients",
    },
    "Dashboard": {
        "onload": "frappe_rahkaran.reporting.workforce_localization.workforce_dashboard_onload",
    },
    "User": {
        "before_save": "frappe_rahkaran.sync.service.clear_manual_user_managed_markers",
    },
    "Employee": {
        "before_save": "frappe_rahkaran.organization.clear_manual_employee_mobile_marker",
        "validate": "frappe_rahkaran.organization.validate_reports_to_chain",
        "on_update": "frappe_rahkaran.organization.sync_employee_issue_role",
        "on_trash": "frappe_rahkaran.organization.remove_employee_issue_role",
    },
    "Department": {
        "before_save": "frappe_rahkaran.organization.clear_manual_department_organization_markers",
    },
    "Issue": {
        "before_insert": "frappe_rahkaran.issue.set_issue_employee",
        "before_save": "frappe_rahkaran.issue.protect_issue_ownership",
    },
}

doctype_js = {
    "Rahkaran Settings": "public/js/rahkaran_settings.js",
}

after_install = "frappe_rahkaran.install.after_install"
after_migrate = "frappe_rahkaran.install.after_migrate"
