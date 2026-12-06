#!/usr/bin/env bash
# One-time systemd setup for teleharvester on a VPS. Idempotent.
# The unit is installed as a root-owned copy, not a symlink into the repo: the
# repo belongs to the teleharvester user, and a unit it could edit would run
# whatever it says. After the unit changes in the repo, re-run this script.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER=teleharvester
UNIT=teleharvester-bot.service

if [ "$(id -u)" -ne 0 ]; then
    echo "Root required: sudo $0" >&2
    exit 1
fi
# The unit's paths are fixed (WorkingDirectory=, ExecStart=).
if [ "$REPO_DIR" != /opt/teleharvester ]; then
    echo "The repo must be at /opt/teleharvester (it's at $REPO_DIR) — see README.md → Deployment" >&2
    exit 1
fi

echo "== 1/2 user $APP_USER =="
if ! id -u "$APP_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "/var/lib/$APP_USER" --create-home --shell /usr/sbin/nologin "$APP_USER"
    echo "  created"
fi
chown -R "$APP_USER:$APP_USER" "$REPO_DIR"
chmod 750 "$REPO_DIR"
echo "  $REPO_DIR owned by $APP_USER"

echo
echo "== 2/2 systemd unit =="
rm -f "/etc/systemd/system/$UNIT"  # an old symlink into the repo
install -m 644 -o root -g root "$REPO_DIR/deploy/$UNIT" "/etc/systemd/system/$UNIT"
echo "  /etc/systemd/system/$UNIT"
systemctl daemon-reload

cat <<'MSG'

Done. The unit is installed but NOT started. Next, by hand:

  systemctl enable --now teleharvester-bot
  journalctl -u teleharvester-bot -f

Details — README.md → Deployment
MSG
