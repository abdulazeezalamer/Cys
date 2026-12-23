#!/usr/bin/env bash
# تحديث تلقائي: يسحب آخر نسخة من مستودع Cys، ويركّب ملفات السيرفر إذا تغيّرت.
# يشغّله مؤقّت systemd كل دقيقة. يركّب ملفات محددة فقط (ما يشغّل سكربتات من المستودع).
set -uo pipefail
REPO=/home/opc/Cys
cd "$REPO" || exit 0
sudo -u opc git fetch -q origin main 2>/dev/null || exit 0
OLD=$(sudo -u opc git rev-parse HEAD)
NEW=$(sudo -u opc git rev-parse origin/main)
[ "$OLD" = "$NEW" ] && exit 0
sudo -u opc git reset -q --hard origin/main
CHANGED=$(sudo -u opc git diff --name-only "$OLD" "$NEW")
echo "update $OLD -> $NEW: $(echo $CHANGED | tr '\n' ' ')"
if echo "$CHANGED" | grep -qx "server/cys_rag.py"; then
  install -m 755 "$REPO/server/cys_rag.py" /usr/local/bin/cys_rag.py && systemctl restart cys-rag && echo "cys-rag restarted"
fi
if echo "$CHANGED" | grep -qx "server/cys_update.sh"; then
  install -m 755 "$REPO/server/cys_update.sh" /usr/local/bin/cys_update.sh && echo "updater updated"
fi
