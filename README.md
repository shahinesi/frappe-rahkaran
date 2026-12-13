# Frappe Rahkaran

اپ `frappe_rahkaran` یک افزونه مستقل Frappe برای اتصال SessionLogin راهکاران ERP به API گزارش‌گیری آن و همگام‌سازی کنترل‌شده با ERPNext است.

## معماری

`Rahkaran Settings → SessionLogin و مدیریت نشست → Reporting API → نگاشت قابل تنظیم → Employee و User استاندارد ERPNext`

اپ از Login مبتنی بر Session و Cookie پویا استفاده می‌کند. رمز عبور پیش از Login با RSA PKCS#1 v1.5 رمز می‌شود. نشست در Cache زمان‌دار Frappe نگهداری می‌شود و در صورت انقضا با Credential ذخیره‌شده دوباره ساخته می‌شود. اتصال مستقیم SQL Server در این اپ وجود ندارد.

## وضعیت قرارداد

قرارداد SessionLogin، مسیر Reporting، شکل کلی بخش‌های گزارش و محدودیت‌های پاسخ از پیاده‌سازی مرجع استخراج شده‌اند. نسخه رسمی API و پاسخ زنده در دسترس نیستند. مسیرهای گزارش کارکنان و ساختار سازمانی و ستون‌ها **تأییدنشده** هستند؛ مدیر باید مسیر و بخش گزارش را با قابلیت Inspect در همان نصب بررسی و سپس نگاشت ستون‌ها را تنظیم کند. تا آن زمان Sync سازمانی و شناسایی قطعی فیلدهای کارکنان تأییدشده محسوب نمی‌شوند.

## قابلیت‌ها

- تنظیمات Singleton و Password Field محافظت‌شده Frappe
- SessionLogin، انقضای مبتنی بر قرارداد مرجع و احراز مجدد محدود
- API Client مرکزی با HTTPS، TLS معتبر، Timeout و سقف اندازه پاسخ
- Inspect گزارش برای دیدن عنوان، ستون و تعداد ردیف‌ها بدون نمایش Cookie یا Credential
- نگاشت قابل تنظیم گزارش کارکنان به Employee و User استاندارد
- گزارش اجرای Sync و Job زمان‌بندی‌شده Frappe
- دسترسی سلسله‌مراتبی Issue استاندارد ERPNext در سمت سرور

## نصب عمومی

نسخه Frappe/ERPNext هدف در حال حاضر `v17` است. در Bench:

```bash
bench get-app https://github.com/shahinesi/frappe-rahkaran --branch codex/rahkaran-api-rearchitecture
bench --site <site> install-app frappe_rahkaran
bench --site <site> migrate
```

## راه‌اندازی

1. در Desk، `Rahkaran Settings` را باز کنید و HTTPS Base URL، Username و Password را ذخیره کنید.
2. `Test Login` را اجرا کنید. موفقیت آن فقط Login را تأیید می‌کند.
3. مسیر گزارش را پس از تأیید در نصب خود وارد و `Inspect Employee Report` را اجرا کنید.
4. عنوان بخش و نگاشت ستون‌ها را فقط بر اساس خروجی واقعی گزارش ثبت کنید.
5. ابتدا Dry Run اجرا و نتیجه را بازبینی کنید؛ سپس Sync واقعی را آغاز کنید.

جزئیات در [راهنمای تنظیمات](docs/setup.md)، [احراز هویت](docs/authentication.md)، [همگام‌سازی](docs/synchronization.md)، [امنیت](docs/security.md) و [API](docs/api.md) است.

## تست

```bash
bench --site <site> run-tests --app frappe_rahkaran
```

تست واحد شبکه را Mock می‌کند؛ این تست‌ها جای Login واقعی به Rahkaran ERP یا بررسی قرارداد گزارش در نصب مشتری را نمی‌گیرند. جزئیات [testing.md](docs/testing.md).

## سازگاری و وابستگی‌ها

- Frappe `>=17.0.0-dev,<18.0.0`
- ERPNext `>=17.0.0-dev,<18.0.0`
- Python `cryptography` برای RSA
- از HRMS برای نگهداری Employeeها در ERPNext استفاده می‌شود، اما نصب HRMS توسط این اپ تحمیل نمی‌شود.

مجوز: MIT.
