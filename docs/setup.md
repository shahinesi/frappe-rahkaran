# نصب و تنظیم اتصال

## نصب

1. نسخهٔ Frappe، ERPNext و Python را با محدودهٔ سازگاری بسته تطبیق دهید.
2. از سایت و فایل‌هایش Backup قابل‌خواندن تهیه کنید و مسیر بازگشت را مشخص کنید.
3. اپ را با Bench دریافت کنید و روی سایت موردنظر نصب کنید:

```bash
bench get-app frappe_rahkaran <repository-url>
bench --site <site-name> install-app frappe_rahkaran
bench --site <site-name> migrate
```

4. Desk را باز کنید و `Rahkaran Settings` را با نقش System Manager تنظیم کنید.

## اتصال

- Base URL باید HTTPS باشد و نباید شامل رمز، query string یا path باشد.
- Username و Password را فقط در فرم تنظیمات وارد کنید. Password با نوع فیلد امن Frappe ذخیره می‌شود.
- Login Method فعلاً `SessionLogin` است.
- Timeout و TTL نشست را براساس رفتار تأییدشدهٔ سرویس تنظیم کنید؛ پیش‌فرض TTL و آستانهٔ نوسازی از کد مرجع است و پاسخ زندهٔ سرور محسوب نمی‌شود.
- پیش از Sync مسیر دو گزارش را با `Test Employee Report` و `Test Organization Report` بررسی کنید. مسیرهای پیش‌فرض تا زمان موفقیت آزمون برای همان سرویس `UNVERIFIED` هستند.
- نگاشت JSON را تنها پس از مشاهده و تأیید Headers و Rows واقعی وارد کنید.

## فعال‌سازی کاربر

هرگز شناسهٔ ملی را به‌عنوان گذرواژه به‌کار نبرید. پیام خوش‌آمد Frappe را فقط پس از آزمون خروجی ایمیل فعال کنید. در نبود ایمیل قابل‌اعتماد، حساب‌ها را آمادهٔ ورود اعلام نکنید و گذرواژهٔ مشترک نسازید.
