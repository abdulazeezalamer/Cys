#!/usr/bin/env bash
# يشغّل خدمة البحث في الأرشيف (cys-rag) ويوصلها بالرابط الثابت عبر Caddy.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
sudo install -m 755 "$DIR/cys_rag.py" /usr/local/bin/cys_rag.py
sudo tee /etc/systemd/system/cys-rag.service >/dev/null <<'U'
[Unit]
Description=CYS archive search (RAG)
After=network-online.target ollama.service

[Service]
User=opc
Environment=CYS_RAG_DIR=/home/opc/rag
ExecStart=/usr/bin/python3 /usr/local/bin/cys_rag.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
U
# Caddy: /cys/* يروح لخدمة البحث
if ! grep -q "handle /cys/\*" /etc/caddy/Caddyfile; then
  sudo sed -i 's#\thandle @ollama {#\thandle /cys/* {\n\t\treverse_proxy 127.0.0.1:11436 {\n\t\t\tflush_interval -1\n\t\t}\n\t}\n\thandle @ollama {#' /etc/caddy/Caddyfile
fi
sudo caddy validate --config /etc/caddy/Caddyfile >/dev/null && sudo systemctl reload caddy
sudo systemctl daemon-reload
sudo systemctl enable --now cys-rag
