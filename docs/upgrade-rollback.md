# ارتقا و بازگشت

## ارتقا

1. تغییرات نسخه و حداقل نسخه Frappe/ERPNext را بخوانید.
2. Backup کامل قابل‌بازیابی و image فعلی Stage تهیه و تأیید کنید.
3. روی restore/test site ابتدا `install-app` یا `migrate` لازم را اجرا و Smoke Test بگیرید.
4. image جدید را فقط به سرویس‌های Stage وصل کنید و وضعیت UI، API، Job و log را بسنجید.
5. در صورت قبولی، گزارش آمادگی Production تهیه کنید؛ این repository هیچ استقرار Production را اجرا نمی‌کند.

## بازگشت

اگر Migration شکست خورد، image قبلی را دوباره اجرا کنید. اگر schema تغییر کرده باشد، سایت Stage را از آخرین Backup کامل restore کنید و سپس سازگاری image قبلی را بسنجید. صرفاً کد را downgrade نکنید وقتی دیتابیس مهاجرت کرده است.

از `uninstall-app frappe_rahkaran` به‌عنوان راهکار بازگشت استفاده نکنید: uninstall ممکن است Custom Fieldهای لازم برای نگاشت را حذف کند. Employeeها و Issueها دادهٔ ERPNext هستند؛ آن‌ها را حذف نکنید. Helpdesk نیز تا تکمیل مهاجرت داده‌های تاریخی و تأیید جداگانه نصب می‌ماند.
