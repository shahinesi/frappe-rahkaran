# احراز هویت Rahkaran

اپ از SessionLogin استخراج‌شده از پیاده‌سازی مرجع استفاده می‌کند:

1. `GET /Framework/Services/AuthenticationService.svc/Session` برای دریافت شناسهٔ نشست و پارامترهای کلید عمومی RSA.
2. رمزنگاری دقیق `sessionId--password` با RSA PKCS#1 v1.5 و تبدیل خروجی به Hex بزرگ.
3. `POST /Framework/Services/AuthenticationService.svc/Login` با JSON شامل `sessionId`, `username`, `password` و Cookie مرحلهٔ Challenge در صورت وجود.
4. استخراج Cookie از پاسخ موفق با نام پویا.

نام‌های کلید پذیرفته‌شده توسط Parser از قرارداد کد مرجع است. شکل پاسخ زنده در این مستند ثبت نشده و باید با سرویس مقصد تأیید شود. Login فقط روی HTTPS با اعتبارسنجی TLS و Timeout انجام می‌شود.

Credential در Rahkaran Settings نگهداری می‌شود. از کد ملی به عنوان گذرواژهٔ ERPNext استفاده نکنید.
