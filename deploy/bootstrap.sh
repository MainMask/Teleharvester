#!/usr/bin/env bash
# One-time systemd setup for teleharvester on a VPS. Idempotent.
# Units are installed as root-owned copies, not symlinks into the repo: the
# repo belongs to the teleharvester user, and a unit it could edit would run
# whatever it says. After a unit changes in the repo, re-run this script.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER=teleharvester
UNITS=(teleharvester-bot.service teleharvester-alert@.service)

if [ "$(id -u)" -ne 0 ]; then
    echo "Root required: sudo $0" >&2
    exit 1
fi
# The unit's paths are fixed (WorkingDirectory=, ExecStart=).
if [ "$REPO_DIR" != /opt/teleharvester ]; then
    echo "The repo must be at /opt/teleharvester (it's at $REPO_DIR) — see deploy/README.md" >&2
    exit 1
fi

echo "== 1/4 user $APP_USER =="
if ! id -u "$APP_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "/var/lib/$APP_USER" --create-home --shell /usr/sbin/nologin "$APP_USER"
    echo "  created"
fi
chown -R "$APP_USER:$APP_USER" "$REPO_DIR"
chmod 750 "$REPO_DIR"
echo "  $REPO_DIR owned by $APP_USER"

echo
echo "== 2/4 swap =="
"$REPO_DIR/deploy/setup-swap.sh"

echo
echo "== 3/4 systemd units =="
for unit in "${UNITS[@]}"; do
    rm -f "/etc/systemd/system/$unit"  # an old symlink into the repo
    install -m 644 -o root -g root "$REPO_DIR/deploy/systemd/$unit" "/etc/systemd/system/$unit"
    echo "  /etc/systemd/system/$unit"
done
systemctl daemon-reload

echo
echo "== 4/4 journal limit =="
install -d /etc/systemd/journald.conf.d
install -m 644 -o root -g root \
    "$REPO_DIR/deploy/systemd/journald.conf.d/teleharvester.conf" \
    /etc/systemd/journald.conf.d/teleharvester.conf
echo "  /etc/systemd/journald.conf.d/teleharvester.conf"
# Persistent journal: without /var/log/journal, journald writes to tmpfs and
# SystemMaxUse is ignored.
install -d -g systemd-journal -m 2755 /var/log/journal
systemctl restart systemd-journald

cat <<'MSG'

Done. The units are installed; the bot is NOT started. Next, by hand:

  systemctl enable --now teleharvester-bot
  journalctl -u teleharvester-bot -f

  # then check the whole installation (or ⚙️ Настройки → 🩻 Диагностика сервера):
  sudo -u teleharvester .venv/bin/python -m modules.selfcheck

Details — deploy/README.md
MSG
