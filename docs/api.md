# API عمومی اپ

تمام متدها Whitelist شده‌اند و نقش System Manager لازم دارند.

| Method | کاربرد |
|---|---|
| `frappe_rahkaran.api.status` | وضعیت پالایش‌شده اتصال |
| `frappe_rahkaran.api.test_login` | احراز هویت اجباری |
| `frappe_rahkaran.api.connect` | فعال‌سازی اتصال و Login |
| `frappe_rahkaran.api.test_connection` | آزمون Login |
| `frappe_rahkaran.api.inspect_employee_report` | اعتبارسنجی ساختار گزارش کارکنان |
| `frappe_rahkaran.api.inspect_organization_report` | اعتبارسنجی ساختار گزارش ساختار |
| `frappe_rahkaran.api.sync` | Sync یا Dry Run با `dry_run=1` |
| `frappe_rahkaran.api.retry_failed_sync` | تکرار یک Sync ناموفق با `log_name` |
| `frappe_rahkaran.api.disconnect` | قطع اتصال و حذف نشست Cache |

Password، Cookie و ردیف خام گزارش از Status برگردانده نمی‌شوند. Inspect متادیتای عنوان/ستون/تعداد ردیف را برمی‌گرداند.
