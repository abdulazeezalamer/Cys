# سيرفر CYS (أوراكل)

التركيب على السيرفر بالترتيب:

```bash
git clone https://github.com/abdulazeezalamer/Cys.git ~/Cys
bash ~/Cys/server/install.sh        # الوسيط: الرد يكمّل لو طلعت من الصفحة + النفق
bash ~/Cys/server/voice_install.sh  # الصوت: Piper للنطق و whisper.cpp للاستماع
tunnel-url                          # يطلع رابط النفق، حطه في إعدادات الواجهة
```

الخدمات: `ollama`, `cys-relay` (11435), `cys-whisper` (8178), `cloudflared-quick`.
فحص: `curl localhost:11435/cys/health`
