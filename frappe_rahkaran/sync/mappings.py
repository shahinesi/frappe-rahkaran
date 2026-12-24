"""Verified defaults for the Rahkaran-to-HRMS source mappings."""

EMPLOYEE_REPORT_MAPPING_DEFAULTS = {
    "employee_id": "id",
    "employee_number": "employeeCode",
    "national_id": "nationalId",
    "full_name": "fullName",
    "mobile_no": "mobile",
    "employee_status": "stateTitle",
    "inactive_date": "inactiveDatePersian",
    "gender": "gender",
    "gender_title": "genderTitle",
    "date_of_birth": "birthDatePersian",
    "employment_type_id": "employmentTypeId",
    "employment_type": "employmentTypeTitle",
    "designation_name": "jobTitle",
}

ORGANIZATION_REPORT_MAPPING_DEFAULTS = {
    "node_key": "NodeKey",
    "parent_key": "ParentKey",
    "node_type": "NodeType",
    "department_code": "DepartmentCode",
    "department_name": "DepartmentTitle",
    "post_code": "PostCode",
    "post_title": "PostTitle",
    "employee_number": "EmployeeCode",
    "full_name": "EmployeeName",
    "date_of_joining": "EmploymentDate",
    "designation_name": "JobTitle",
    "employee_grade_code": "JobGroupCode",
    "employee_grade_title": "JobGroupTitle",
    "employee_group": "JobClassTitle",
    "employment_date": "EmploymentDate",
    "cost_center": "CostCenterTitle",
    "post_grade": "PostGrade",
    "job_rank": "JobRank",
}

# These are only unambiguous retail cost centers from the verified workbook.
# Other cost centers (including corporate and support units) intentionally do
# not imply a Branch. The ancestor code prevents a cross-location assignment.
BRANCH_COST_CENTER_MAPPING_DEFAULTS = {
    "202101-فروش داخلی-سالن فروش مدرن مرکزی": {
        "branch": "فروشگاه مرکزی",
        "ancestor_department_codes": ["12080000"],
    },
    "202102-فروش داخلی-سالن فروش کلاسیک مرکزی": {
        "branch": "فروشگاه مرکزی",
        "ancestor_department_codes": ["12170000"],
    },
    "202103-فروش داخلی-سالن فروش تخفیفی مرکزی": {
        "branch": "فروشگاه مرکزی",
        "ancestor_department_codes": ["12160000"],
    },
    "202104-فروش داخلی-سالن فروش دستبافت مرکزی": {
        "branch": "فروشگاه مرکزی",
        "ancestor_department_codes": ["12180000"],
    },
    "202107-فروش داخلی-مشاورین فروش فروشگاه مرکزی": {
        "branch": "فروشگاه مرکزی",
        "ancestor_department_codes": ["12080000"],
    },
    "303003-کنترل موجودی و سفارشات-انبار فروشگاه مرکزی": {
        "branch": "فروشگاه مرکزی",
        "ancestor_department_codes": ["12080000"],
    },
    "103003-صندوق و اعتبارات-صندوق فروشگاه ساری": {
        "branch": "فروشگاه ساری",
        "ancestor_department_codes": ["12140000"],
    },
    "202108-فروش داخلی-سالن فروش فرش ساری": {
        "branch": "فروشگاه ساری",
        "ancestor_department_codes": ["12140000"],
    },
    "202110-فروش داخلی-مشاورین فروش فروشگاه ساری": {
        "branch": "فروشگاه ساری",
        "ancestor_department_codes": ["12140000"],
    },
    "202114-فروش داخلی-سالن فروش مبلمان ساری": {
        "branch": "فروشگاه ساری",
        "ancestor_department_codes": ["12140000"],
    },
    "103004-صندوق و اعتبارات-صندوق فروشگاه بابلسر": {
        "branch": "فروشگاه بابلسر",
        "ancestor_department_codes": ["12140000"],
    },
    "202111-فروش داخلی-سالن فروش فرش بابلسر": {
        "branch": "فروشگاه بابلسر",
        "ancestor_department_codes": ["12140000"],
    },
    "202113-فروش داخلی-مشاورین فروش فروشگاه بابلسر": {
        "branch": "فروشگاه بابلسر",
        "ancestor_department_codes": ["12140000"],
    },
}
