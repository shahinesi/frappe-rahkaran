# امنیت

- تمام endpointهای مدیریتی فقط برای System Manager هستند.
- Password در Password Field امن Frappe می‌ماند؛ Cookie فقط در Cache موقت است.
- پاسخ Status و APIها هیچ secretی برنمی‌گردانند.
- URL فقط HTTPS است؛ credential در URL ممنوع، redirect غیرفعال و TLS validation فعال است.
- Timeout درخواست ۳۰ ثانیه برای گزارش و ۱۰ ثانیه برای Login است؛ پاسخ گزارش حداکثر ۸ MiB است.
- 401/403 فقط یک‌بار موجب Login مجدد و تکرار درخواست می‌شود. گزارش POST فقط خواندنی است؛ کد هیچ عملیات نوشتن Rahkaran ندارد.
- مسیر گزارش به `/DataSources/` محدود شده است.
- خطاهای UI امن و پالایش‌شده هستند؛ پاسخ خام Rahkaran و هدرها Log نمی‌شوند.
- Permissionهای Issue در سمت سرور و برای query و دسترسی مستقیم سند کنترل می‌شوند.

مدیریت Base URL در دست مدیر سیستم است؛ دسترسی نقش‌های غیرمجاز به تنظیمات را باز نکنید.
