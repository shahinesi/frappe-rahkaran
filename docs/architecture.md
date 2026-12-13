# معماری

## مسیر داده

`Rahkaran Settings` → SessionLogin Adapter → Session Manager → HTTP Client → Reporting Client → Synchronization Engine → DocTypeهای استاندارد Frappe/ERPNext/HRMS.

Authentication، Cookie و ارسال درخواست در یک مسیر مشترک متمرکزند. گزارش از مسیر `POST /System/ReportingServices/Services/ReportExecutionService.svc/ExportReportToJson` با بدنهٔ `{ "reportPath": "..." }` درخواست می‌شود. قرارداد احراز هویت از پیاده‌سازی مرجع استخراج شده است؛ پاسخ زندهٔ Rahkaran در این مستند ثبت نشده است.

## داده‌های ERPNext

- کارکنان روی `Employee` استاندارد نگاشت می‌شوند و شناسهٔ خارجی در Custom Field اپ نگهداری می‌شود.
- ارتباط Employee و User از `Employee.user_id` است. کاربر براساس کد ملی متنی و دامنهٔ تنظیم‌شده تطبیق داده می‌شود؛ صفر ابتدایی نباید حذف شود.
- `Department`, `Designation` و `Employee.reports_to` فقط وقتی به‌روزرسانی می‌شوند که ستون‌ها و معنای آن‌ها از گزارش واقعی تأیید شده باشد.
- تیکت کارکنان روی `Issue` استاندارد ERPNext می‌ماند. اپ DocType تیکت موازی ایجاد نمی‌کند.

## مرزهای امنیتی

- رمز عبور با Password Field و APIهای رمزگذاری Frappe نگهداری می‌شود.
- Cookie فقط در Cache نشست نگهداری می‌شود و در API یا Log برگردانده نمی‌شود.
- درخواست خارجی HTTPS، اعتبارسنجی TLS و Timeout دارد.
- گزارش JSON از نظر اندازه، تعداد بخش/ستون/ردیف و شکل داده محدود و اعتبارسنجی می‌شود.
- هیچ اتصال مستقیم SQL Server یا ODBC وجود ندارد.

## وضعیت قرارداد داده

آدرس و مسیرهای اولیه گزارش قابل تنظیم‌اند. مسیرهای `/DataSources/007_ActiveEmployeeList` و `/DataSources/008_organizational_structure_tree`، نام بخش‌ها، ستون‌ها، نوع مقادیر، کامل‌بودن Snapshot و معنای تاریخ‌ها تا دریافت پاسخ زندهٔ معتبر `UNVERIFIED` هستند. Sync باید قبل از نوشتن با Inspect/Dry Run ارزیابی شود. تاریخ استخدام از `applyDate` استنتاج نمی‌شود.

هیچ TTL، Refresh Token یا رفتار انقضای اعلام‌شده از سرور در قرارداد رسمی پیدا نشده است. TTL نشست ۳۰ دقیقه و نوسازی ۶۰ ثانیه پیش از انقضا مقادیر پیش‌فرض کد مرجع‌اند و از تنظیمات قابل تغییرند؛ سرور زنده باید پیش از بهره‌برداری تأیید شود.
