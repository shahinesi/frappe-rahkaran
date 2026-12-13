# تست

اجرای تست Frappe:

```bash
bench --site <site> run-tests --app frappe_rahkaran
```

آزمون‌ها باید رمزنگاری، قرارداد دقیق Session/Login و Cookie، محدودیت‌های Reporting، احراز دوباره، API Client و Permissionهای Issue را بپوشانند. تست‌های واحد شبکه از Mock استفاده می‌کنند و Login یا گزارش زنده را ثابت نمی‌کنند.

تست نصب، Migration، Sync زنده، Pagination و نگاشت سازمان تا زمانی که پاسخ واقعی گزارش و سایت Frappe قابل دسترسی نباشند تأیید نشده‌اند.
