# اپ راهکاران برای ERPNext

اپ `frappe_rahkaran` افزونه‌ای مستقل برای ERPNext است. این اپ ساختار کارکنان را از یک نمای فقط‌خواندنی SQL Server به DocType استاندارد `Employee` همگام می‌کند و دسترسی کارکنان و مدیران به DocType استاندارد `Issue` را در سمت سرور محدود می‌کند.

هیچ DocType تیکت جدیدی نمی‌سازد و به Frappe Helpdesk وابستگی ندارد. Helpdesk نصب‌شده تا زمان اعتبارسنجی جایگزین و تصمیم جداگانه برای انتقال داده‌ها باید باقی بماند.

## وضعیت

این شاخه برای ERPNext/Frappe v17 توسعه یافته است. نصب و Migration روی Stage فقط پس از بررسی Backup، وابستگی‌ها و مسیر Rollback انجام می‌شود. اتصال واقعی SQL Server و آزمون‌های دسترسی باید در محیط مجاز اجرا شوند؛ موفقیت آن‌ها بدون اجرای واقعی گزارش نمی‌شود.

## راهنما

- [معماری](docs/architecture.md)
- [نصب و تنظیم](docs/setup.md)
- [همگام‌سازی](docs/sync.md)
- [مدل Permission](docs/permissions.md)
- [تست](docs/testing.md)
- [ارتقا و بازگشت](docs/upgrade-rollback.md)
- [API](docs/api.md)
- [وابستگی‌ها](docs/dependencies.md)

## نصب با Bench

```bash
bench get-app --branch main frappe_rahkaran https://github.com/shahinesi/frappe-rahkaran
bench --site <stage-site> install-app frappe_rahkaran
bench --site <stage-site> migrate
```

اپ روی سایت آزمایشی یا Stage جدا از Production نصب شود. پیش از Migration، از دیتابیس و فایل‌های سایت Backup بگیرید. این پروژه هیچ دستور حذف Helpdesk یا تغییر Production ارائه نمی‌کند.
