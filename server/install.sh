#!/usr/bin/env bash
# يركّب وسيط CYS على سيرفر أوراكل ويحوّل النفق له.
# التشغيل على السيرفر:  bash install.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"

sudo install -m 755 "$DIR/cys_relay.py" /usr/local/bin/cys_relay.py

sudo tee /etc/systemd/system/cys-relay.service >/dev/null <<'EOF'
[Unit]
Description=CYS relay (keeps replies running when the page closes)
After=network-online.target ollama.service
Wants=ollama.service

[Service]
User=opc
ExecStart=/usr/bin/python3 /usr/local/bin/cys_relay.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

# النفق يروح للوسيط (11435) بدل Ollama مباشرة
sudo sed -i 's#--url http://127.0.0.1:11434#--url http://127.0.0.1:11435#' /etc/systemd/system/cloudflared-quick.service

sudo systemctl daemon-reload
sudo systemctl enable --now cys-relay
sleep 1
curl -fsS http://127.0.0.1:11435/cys/health && echo

# نطفّي النفق اليدوي القديم ونشغّل الخدمة
pkill -f "cloudflared tunnel --url http://127.0.0.1:11434" || true
: > /home/opc/tunnel.log
sudo systemctl restart cloudflared-quick
for i in $(seq 1 30); do
  URL=$(tunnel-url || true)
  [ -n "$URL" ] && break
  sleep 1
done
echo "الرابط الجديد: ${URL:-ما طلع، جرّب tunnel-url بعد شوي}"
