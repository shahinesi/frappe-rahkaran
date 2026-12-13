# API

همهٔ مسیرها از REST استاندارد Frappe با `POST /api/method/<method>` فراخوانی می‌شوند و System Manager لازم دارند.

| Method | پارامتر | کار |
|---|---|---|
| `frappe_rahkaran.api.test_connection` | — | بررسی اتصال و ستون‌های View بدون برگرداندن دادهٔ کارکنان |
| `frappe_rahkaran.api.sync` | `dry_run` (پیش‌فرض 0) | اجرای دستی یا شبیه‌سازی Sync |
| `frappe_rahkaran.api.retry_failed_sync` | `log_name`, `dry_run` | Retry اجرای ناموفق |

نمونه:

```http
POST /api/method/frappe_rahkaran.api.sync
Content-Type: application/json

{"dry_run": 1}
```

پاسخ Sync شامل موفقیت، شناسهٔ Log و شمارنده‌هاست و هیچ ردیف خام یا secret برنمی‌گرداند. دسترسی به Issue با APIهای استاندارد Frappe از Hookهای permission عبور می‌کند؛ endpoint اختصاصی دورزننده‌ای تعریف نشده است.
