# سيرفر CYS (أوراكل)

- الرابط الثابت: https://150-230-244-202.sslip.io (Caddy + HTTPS)
- الخدمات: `ollama`، `cys-rag` (البحث في الأرشيف، 11436)، `caddy`، `cys-update.timer`
- التحديث تلقائي: كل دقيقة يسحب السيرفر آخر نسخة من هذا المستودع، ويركّب `server/cys_rag.py` و`server/cys_update.sh` إذا تغيّرا.
- فحص: `curl https://150-230-244-202.sslip.io/cys/health`
