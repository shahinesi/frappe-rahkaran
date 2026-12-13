# API اپ

متدهای Whitelist‌شده از REST استاندارد Frappe با `POST /api/method/<method>` فراخوانی می‌شوند. عملیات تنظیمات و همگام‌سازی نیازمند System Manager هستند. Password و Cookie هیچ‌گاه در پاسخ API برگردانده نمی‌شوند.

| Method | ورودی | کاربرد |
|---|---|---|
| `frappe_rahkaran.api.status` | — | وضعیت اتصال و Sync بدون Secret |
| `frappe_rahkaran.api.test_login` | — | Login آزمایشی |
| `frappe_rahkaran.api.connect` | — | فعال‌سازی اتصال و Login |
| `frappe_rahkaran.api.disconnect` | — | غیرفعال‌سازی اتصال و پاک‌کردن نشست Cache |
| `frappe_rahkaran.api.test_report` | `report_type` | دریافت و اعتبارسنجی فرادادهٔ گزارش تنظیم‌شده |
| `frappe_rahkaran.api.sync` | `dry_run` | Dry Run یا Sync دستی |
| `frappe_rahkaran.api.retry_failed_sync` | `log_name`, `dry_run` | اجرای مجدد Log ناموفق |

Report typeهای `employee` و `organization` به مسیرهای قابل تنظیم متصل‌اند. محتویات کامل گزارش باید پیش از Sync با ابزار Inspect/Dry Run ارزیابی شود؛ هیچ API عمومی برای افشای رمز یا Cookie وجود ندارد.

نمونه:

```http
POST /api/method/frappe_rahkaran.api.test_login
Content-Type: application/json
```

مسیرها و شکل پاسخ Rahkaran در این اپ تغییر نمی‌کنند. API رسمی راهکاران OpenAPI مستندشده ندارد؛ قرارداد کد مرجع تنها مبنای پیاده‌سازی است و پاسخ زنده برای هر استقرار باید جداگانه تأیید شود.
