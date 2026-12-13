# احراز هویت

پیاده‌سازی بر اساس `session-login.adapter.ts` در Branch `dev` مرجع انجام شده است؛ API Version رسمی منتشر نشده.

1. `GET /Framework/Services/AuthenticationService.svc/Session` با `Accept: application/json`.
2. استخراج `id` یا `sessionId`، modulus از `M`/`rsa.M`/`rsa_m` و exponent از `E`/`rsa.E`/`rsa_e`؛ Parser مرجع JSON و XML را می‌خواند.
3. رمزنگاری UTF-8 مقدار `sessionId--password` با کلید RSA عمومی و PKCS#1 v1.5؛ خروجی Hex uppercase.
4. `POST /Framework/Services/AuthenticationService.svc/Login` با JSON شامل `sessionId`, `username`, `password` رمز‌شده. Cookie چالش در صورت وجود ارسال می‌شود.
5. Cookie از Set-Cookie پاسخ Login استخراج می‌شود؛ نام Cookie ثابت نیست.

نمونه‌های ساختار بالا از کد مرجع هستند، نه پاسخ زنده. خطای credential با پیام عمومی گزارش می‌شود و body پاسخ Login در Log نمی‌آید.

روش‌های SslLogin و WebForm در نسخه اول پیاده‌سازی نشده‌اند؛ فقط SessionLogin فعال است.
