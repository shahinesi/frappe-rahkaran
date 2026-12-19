# API

تمام متدهای عمومی با REST API استاندارد Frappe و مسیر `POST /api/method/<method>` فراخوانی می‌شوند. هر متد پیش از دسترسی یا تغییر تنظیمات، نقش `System Manager` را بررسی می‌کند. رمز، Cookie و پاسخ خام حاوی اطلاعات اتصال در API response بازگردانده نمی‌شوند.

| متد | ورودی | کاربرد |
|---|---|---|
| `frappe_rahkaran.api.status` | — | وضعیت اتصال، آخرین Login/API/Sync و خطای پالایش‌شده |
| `frappe_rahkaran.api.test_login` | — | Login آزمایشی و نمایش زمان انقضا |
| `frappe_rahkaran.api.connect` | — | فعال‌سازی اتصال و Login |
| `frappe_rahkaran.api.disconnect` | — | غیرفعال‌کردن اتصال و حذف نشست Cache |
| `frappe_rahkaran.api.test_connection` | — | سازگاری برای آزمایش Login؛ API جداگانهٔ Ping مستند نشده است |
| `frappe_rahkaran.api.test_report` | `report_type`: `employee` یا `organization` | دریافت و Inspect فرادادهٔ گزارش تنظیم‌شده |
| `frappe_rahkaran.api.inspect_employee_report` | — | Inspect گزارش کارکنان |
| `frappe_rahkaran.api.inspect_organization_report` | — | Inspect گزارش سازمانی |
| `frappe_rahkaran.api.sync` | `dry_run` (پیش‌فرض `0`) | قرار دادن Sync دستی یا Dry Run در صف `long` و بازگرداندن شناسهٔ Job |
| `frappe_rahkaran.api.get_sync_job_status` | `job_id` | دریافت وضعیت Job و نتیجهٔ نهایی؛ فقط System Manager |
| `frappe_rahkaran.api.retry_failed_sync` | `log_name`, `dry_run` | قرار دادن اجرای مجدد Sync ناموفق در صف `long` |

نمونه:

```http
POST /api/method/frappe_rahkaran.api.sync
Content-Type: application/json

{"dry_run": 1}
```

متد Inspect عنوان و ساختار گزارش را برای مدیر برمی‌گرداند تا نگاشت قابل بررسی باشد. از این API برای خروجی گرفتن عمومی یا دور زدن مجوزهای ERPNext استفاده نکنید. دسترسی Issue با Permission Hookهای سمت سرور اپ کنترل می‌شود.

درخواست Sync سریعاً با وضعیت `Queued` پاسخ می‌دهد تا درخواست وب از محدودیت زمانی Gunicorn عبور نکند. کلاینت نتیجه را با `get_sync_job_status` و شناسهٔ بازگشتی پیگیری می‌کند؛ Sync واقعی و Dry Run هر دو در صف پس‌زمینه اجرا می‌شوند.
