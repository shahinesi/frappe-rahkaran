# احراز هویت

نسخهٔ فعلی از روش `SessionLogin` استفاده می‌کند.

1. اپ درخواست `GET /Framework/Services/AuthenticationService.svc/Session` را با `Accept: application/json` می‌فرستد.
2. `sessionId` و کلید عمومی RSA از پاسخ ساختاریافته استخراج می‌شوند؛ نام‌های جایگزین پشتیبانی‌شده در Parser مطابق کد مرجع هستند.
3. رشتهٔ `<sessionId>--<password>` با RSA PKCS#1 v1.5 رمز می‌شود و به صورت Hex بزرگ در بدنهٔ Login قرار می‌گیرد.
4. اپ `POST /Framework/Services/AuthenticationService.svc/Login` را می‌فرستد و Cookie را پویا از پاسخ استخراج می‌کند؛ Cookie چالش نیز مطابق رفتار Adapter مرجع پشتیبانی می‌شود.

Base URL باید HTTPS باشد، Redirect دنبال نمی‌شود و Timeout محدود است. قرارداد رسمی نسخه‌بندی‌شدهٔ OpenAPI در دسترس نیست؛ بنابراین این شرح قرارداد پیاده‌سازی مرجع است و پاسخ زندهٔ هر نصب باید آزموده شود.
