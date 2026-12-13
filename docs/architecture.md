# معماری

## زنجیرهٔ اتصال

`Rahkaran Settings → SessionLogin Adapter → Frappe Cache/Lock → HTTP Client → Reporting Response Validator → Employee Synchronization → ERPNext`

تمام درخواست‌های Reporting از Client مرکزی می‌گذرند. API Version در سورس مرجع مشخص نشده و Connector نسخه‌ای را ادعا نمی‌کند. Base URL روی HTTPS اعتبارسنجی می‌شود، redirect خودکار غیرفعال است و TLS verify پیش‌فرض requests دست‌نخورده باقی می‌ماند.

## بخش‌های اپ

- `auth/crypto.py`: رمزنگاری RSA PKCS#1 v1.5 و Hex بزرگ.
- `auth/session_login.py`: دریافت Challenge، استخراج Session ID و RSA key، Login و گرفتن Cookie.
- `auth/session_manager.py`: نشست موقت Cache، قفل بین‌پردازه‌ای، انقضای قراردادی ۳۰ دقیقه و نوسازی پیش از ۶۰ ثانیه.
- `client/http_client.py`: HTTPS، Timeout، سقف ۸ MiB، Retry محدود، re-login فقط یک‌بار پس از 401/403.
- `reporting/report_client.py`: اعتبارسنجی Title/Headers/Rows، حداکثر ۵۰ بخش، ۱۰۰ ستون و ۲۰٬۰۰۰ ردیف در هر بخش.
- `sync/service.py`: نگاشت صریح و قابل تنظیم به Employee/User استاندارد؛ هیچ نام ستون مشخصی فرض نمی‌شود.
- `permissions/issue.py`: دسترسی سمت سرور به Issue استاندارد با Employee.reports_to.

## محدودیت داده

کد گزارش‌ها و نام ستون‌های زنده تأیید نشده‌اند. برای همین مسیر گزارش پیش‌فرض خالی است، Inspect فقط ساختار عمومی را نمایش می‌دهد و Sync تا تنظیم مسیر، عنوان بخش و نگاشت ستون‌ها انجام نمی‌شود. گزارش ساختار سازمانی در این نسخه فقط قابل Inspect است؛ تبدیل آن به Department/Designation و تعیین مدیران تا تأیید قرارداد گزارش پیاده‌سازی نشده است.

## Issue

تیکت، وضعیت و تاریخچه از DocType استاندارد ERPNext `Issue` استفاده می‌کنند. اپ DocType تیکت جداگانه نمی‌سازد و Support Team را خودکار به کاربران عادی نمی‌دهد. Hookهای Issue و Communication در Frappe سطح Query و دسترسی سند را محدود می‌کنند.
