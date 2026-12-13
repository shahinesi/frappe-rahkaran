# وابستگی‌ها

- Frappe `>=17.0.0-dev,<18.0.0`
- ERPNext `>=17.0.0-dev,<18.0.0`
- Python `>=3.14` مطابق محیط Stage بررسی‌شده
- Python package `pyodbc >=5.1,<6`
- Microsoft ODBC Driver for SQL Server و unixODBC در image runtime، با نسخهٔ سازگار با سیستم‌عامل image
- Redis برای قفل هم‌زمانی Sync
- SQL Server View و کاربر محدود به SELECT؛ قرارداد نام ستون‌ها و معانی داده باید از DBA/مالک راهکاران دریافت شود.

هیچ وابستگی به Frappe Helpdesk، HRMS، Telephony یا Insights در package یا hooks تعریف نشده است. SQL Server driver و دسترسی شبکه جزو image/runtime هستند و صرف نصب `pyodbc` کافی نیست.
