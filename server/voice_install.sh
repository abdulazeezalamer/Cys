#!/usr/bin/env bash
# يركّب الصوت على سيرفر أوراكل (ARM):
#   Piper  للنطق   (صوت عربي ar_JO-kareem)
#   whisper.cpp للاستماع (موديل small، يفهم العربي)
# كله يشتغل على المعالج، بدون أي اشتراك أو حد استخدام.
# التشغيل على السيرفر:  bash voice_install.sh
set -euo pipefail
WHISPER_MODEL="${WHISPER_MODEL:-small}"

echo "== أدوات البناء"
sudo dnf install -y -q git cmake gcc-c++ make tar curl

echo "== Piper"
sudo mkdir -p /opt/piper/voices
if [ ! -x /opt/piper/piper/piper ]; then
  curl -fsSL https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_aarch64.tar.gz \
    | sudo tar -xz -C /opt/piper
fi
V=https://huggingface.co/rhasspy/piper-voices/resolve/main/ar/ar_JO/kareem/medium
for f in ar_JO-kareem-medium.onnx ar_JO-kareem-medium.onnx.json; do
  [ -s "/opt/piper/voices/$f" ] || sudo curl -fsSL -o "/opt/piper/voices/$f" "$V/$f"
done
echo "مرحبا، هذا اختبار الصوت." | /opt/piper/piper/piper --model /opt/piper/voices/ar_JO-kareem-medium.onnx --output_file /tmp/cys_tts_test.wav
ls -la /tmp/cys_tts_test.wav

echo "== whisper.cpp"
if [ ! -d /opt/whisper.cpp ]; then
  sudo git clone --depth 1 https://github.com/ggml-org/whisper.cpp /opt/whisper.cpp
  sudo chown -R opc:opc /opt/whisper.cpp
fi
cd /opt/whisper.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DWHISPER_BUILD_TESTS=OFF >/dev/null
cmake --build build -j"$(nproc)" --config Release --target whisper-server
[ -s "models/ggml-$WHISPER_MODEL.bin" ] || bash ./models/download-ggml-model.sh "$WHISPER_MODEL"

sudo tee /etc/systemd/system/cys-whisper.service >/dev/null <<EOF
[Unit]
Description=CYS speech-to-text (whisper.cpp)
After=network-online.target

[Service]
User=opc
WorkingDirectory=/opt/whisper.cpp
ExecStart=/opt/whisper.cpp/build/bin/whisper-server -m /opt/whisper.cpp/models/ggml-$WHISPER_MODEL.bin -l ar -t 4 --host 127.0.0.1 --port 8178
Restart=always
RestartSec=3
Nice=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now cys-whisper
sudo systemctl restart cys-relay 2>/dev/null || true
sleep 3
curl -fsS http://127.0.0.1:11435/cys/health && echo
