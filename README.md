# اتصال Rahkaran برای Frappe و ERPNext

`frappe_rahkaran` یک اپ مستقل Frappe برای احراز هویت با Rahkaran ERP، دریافت گزارش‌های JSON و همگام‌سازی کنترل‌شده با DocTypeهای استاندارد ERPNext و HRMS است.

## معماری

```text
Rahkaran Settings → SessionLogin → Session Manager → API Client
                 → Reporting API → Employee / User / Department / Designation
```

احراز هویت بر پایه دریافت Session و کلید RSA، رمزنگاری رمز عبور با RSA PKCS#1 v1.5 و نگهداری Cookie نشست در Cache است. گزارش‌ها از `ExportReportToJson` دریافت می‌شوند. مسیرها و نگاشت ستون‌ها در تنظیمات قابل تغییرند.

## قابلیت‌ها

- تنظیمات Singleton با فیلد رمز عبور امن Frappe و دسترسی محدود به System Manager
- مدیریت نشست، Timeout، نوسازی و احراز هویت مجدد محدود
- آزمون Login و دریافت گزارش بدون ثبت دادهٔ خام یا Secret در Log
- Dry Run و Sync تکرارپذیر با گزارش اجرا و قفل هم‌زمانی
- همگام‌سازی روی Employee و User استاندارد؛ پشتیبانی از Department، Designation و `reports_to` در صورت تأیید نگاشت منبع
- مجوزهای سمت سرور برای Issue استاندارد ERPNext در صورت نصب ERPNext

گزارش‌ها و ستون‌های Rahkaran باید با پاسخ واقعی همان استقرار تأیید شوند. مسیرهای پیش‌فرض نمونه‌اند و تا زمان آزمون اتصال، تأییدشده محسوب نمی‌شوند. این اپ به دیتابیس SQL Server یا ODBC وصل نمی‌شود.

## نصب عمومی

اپ را از شاخهٔ انتشار سازگار با نسخهٔ Frappe/ERPNext خود دریافت و با Bench نصب کنید. پیش از Migration، سازگاری نسخه‌ها و Backup قابل بازیابی را بررسی کنید.

```bash
bench get-app frappe_rahkaran https://github.com/shahinesi/frappe-rahkaran
bench --site <site-name> install-app frappe_rahkaran
bench --site <site-name> migrate
```

جزئیات تنظیم اتصال، امنیت، Sync، API و تست در [مستندات](docs/architecture.md) آمده است. اتصال زنده و Sync واقعی فقط پس از ارائهٔ Credential و تأیید قرارداد گزارش قابل اعلام است.
