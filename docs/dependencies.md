# وابستگی‌ها

- Frappe `>=17.0.0-dev,<18.0.0`
- ERPNext `>=17.0.0-dev,<18.0.0`
- Python `>=3.14,<3.15` مطابق شاخه v17 بررسی‌شده
- کتابخانه‌های استاندارد Frappe: `requests` برای HTTP و `cryptography` برای RSA
- Redis فعال در نصب Frappe برای Cache نشست و Lock بین Workerها
- HRMS برای امکانات منابع انسانی توصیه می‌شود؛ اپ به‌صورت نصب‌پذیر فقط ERPNext را به‌عنوان `required_apps` اعلام می‌کند.

اپ وابستگی به SQL driver، کتابخانهٔ ODBC، Frappe Helpdesk یا سرویس Rahkaran write API ندارد.
