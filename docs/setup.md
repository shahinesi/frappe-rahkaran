# نصب و تنظیم

## نصب روی Stage

1. نسخهٔ Frappe و ERPNext، وابستگی‌های سیستم‌عامل و سلامت سایت Stage را ثبت کنید.
2. از دیتابیس، فایل‌های عمومی و خصوصی و تنظیم سایت Backup قابل‌بازیابی بگیرید.
3. تصویر Stage را با اپ و درایور ODBC موردنیاز بسازید؛ قبل از دسترسی به شبکهٔ SQL Server، package و Driver را داخل همان تصویر بررسی کنید.
4. اپ را روی سایت Stage نصب و سپس Migration را اجرا کنید. ابتدا روی سایت بازیابی/آزمایشی اجرا شود.
5. Backup و image قبلی را نگه دارید تا بازگشت از طریق image قبلی یا restore ممکن باشد.

```bash
bench get-app --branch main frappe_rahkaran https://github.com/shahinesi/frappe-rahkaran
bench --site <stage-site> install-app frappe_rahkaran
bench --site <stage-site> migrate
```

## تنظیم اتصال محرمانه

رمز در `Rahkaran Settings` یا Git ذخیره نمی‌شود. یکی از دو روش را در محیط runtime انتخاب کنید:

- Environment: `RAHKARAN_SQL_SERVER`, `RAHKARAN_SQL_DATABASE`, `RAHKARAN_SQL_USERNAME`, `RAHKARAN_SQL_PASSWORD`; اختیاری: `RAHKARAN_SQL_DRIVER`, `RAHKARAN_SQL_TIMEOUT`, `RAHKARAN_SQL_ENCRYPT`, `RAHKARAN_SQL_TRUST_SERVER_CERTIFICATE`.
- `site_config.json`: کلید `rahkaran_sql` با همان نام‌های کوچک `server`, `database`, `username`, `password`, `driver`, `timeout`, `encrypt`, `trust_server_certificate`.

برای SQL یک حساب اختصاصی با دسترسی SELECT فقط روی View تعیین‌شده بسازید. گزینهٔ ODBC با `ApplicationIntent=ReadOnly` و حالت readonly تنظیم می‌شود؛ مجوز دیتابیس همچنان کنترل اصلی است. مقدار رمز را در ترمینال مشترک یا چت وارد نکنید.

## تنظیم View و نگاشت

در Desk، `Rahkaran Settings` را با کاربر System Manager باز کنید. schema و نام View را وارد کنید. نمونهٔ ساختاری زیر فقط قالب است؛ نام ستون‌ها را با خروجی واقعی DBA جایگزین کنید:

```json
{
  "employee_id": "<external_employee_id_column>",
  "employee_name": "<full_name_column>",
  "email": "<work_email_column>",
  "manager_id": "<manager_employee_id_column>",
  "company": "<erpnext_company_name_column>",
  "department": "<department_name_column>",
  "designation": "<designation_name_column>",
  "gender": "<gender_name_column>",
  "date_of_birth": "<birth_date_column>",
  "date_of_joining": "<join_date_column>"
}
```

`employee_id` و `employee_name` لازم‌اند؛ جنسیت، تاریخ تولد و تاریخ شروع برای ساخت Employee تازه لازم هستند. ایمیل فقط به User موجود وصل می‌شود؛ کاربر خودکار ساخته نمی‌شود. `default_company` در صورت نبود مقدار Company در منبع، برای ایجاد Employee به‌کار می‌رود. ابتدا Test Connection و سپس Dry Run اجرا کنید.

برای تبدیل مقادیر کدگذاری‌شدهٔ منبع به نام‌های واقعی ERPNext، از `Value Mapping (JSON)` استفاده کنید. فقط Company، Department، Designation، Gender و Status قابل نگاشت‌اند. نمونهٔ زیر صرفاً شکل تنظیم است و مقادیر باید از View واقعی استخراج شوند:

```json
{
  "gender": {"<source_code_a>": "<ERPNext Gender name>", "<source_code_b>": "<ERPNext Gender name>"},
  "status": {"<source_status>": "Active"}
}
```
