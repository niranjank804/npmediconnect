#!/usr/bin/env bash
# NP MediConnect AI — one-shot VPS setup for Ubuntu 22.04 / 24.04.
#
# Run as root on a fresh Hostinger VPS, from the directory containing the app:
#     sudo bash deploy/setup.sh ai.npmediconnect.com
#
# It installs Python and Caddy, creates a locked-down service user, installs the
# app under /opt/npmediconnect, and configures HTTPS. It is safe to re-run.
set -euo pipefail

DOMAIN="${1:-}"
if [[ -z "$DOMAIN" ]]; then
  echo "Usage: sudo bash deploy/setup.sh <domain>    e.g. ai.npmediconnect.com" >&2
  exit 1
fi

APP_DIR=/opt/npmediconnect
APP_USER=npmc
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip curl debian-keyring \
  debian-archive-keyring apt-transport-https ca-certificates gnupg

if ! command -v caddy >/dev/null 2>&1; then
  echo "==> Installing Caddy (handles HTTPS certificates automatically)"
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
    | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
    | tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  apt-get update -qq && apt-get install -y -qq caddy
fi

echo "==> Creating service user '$APP_USER'"
id -u "$APP_USER" >/dev/null 2>&1 || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"

echo "==> Installing application to $APP_DIR"
mkdir -p "$APP_DIR"
# Keep data/ and .env — re-running must never wipe patient records or secrets.
for item in app run.py requirements.txt; do
  rm -rf "${APP_DIR:?}/$item"
  cp -r "$SRC_DIR/$item" "$APP_DIR/"
done

python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

if [[ ! -f "$APP_DIR/.env" ]]; then
  echo "==> Writing a starter .env (you must fill in the keys)"
  SECRET="$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
  ADMIN_PW="$(python3 -c 'import secrets;print(secrets.token_urlsafe(18))')"
  cat > "$APP_DIR/.env" <<EOF
ANTHROPIC_API_KEY=
OPENAI_API_KEY=

NPMC_MODEL=claude-opus-5
NPMC_ROUTER_MODEL=claude-haiku-4-5
NPMC_EMBED_MODEL=text-embedding-3-small

NPMC_SITE_URL=https://www.npmediconnect.com/
NPMC_CRAWL_MAX_PAGES=80
NPMC_SYNC_INTERVAL_MIN=360

NPMC_HOST=127.0.0.1
NPMC_PORT=8040
NPMC_DATA_DIR=$APP_DIR/data
NPMC_ADMIN_USER=admin
NPMC_ADMIN_PASSWORD=$ADMIN_PW
NPMC_SECRET_KEY=$SECRET

NPMC_PUBLIC_URL=https://$DOMAIN
NPMC_ALLOWED_ORIGINS=https://npmediconnect.com,https://www.npmediconnect.com
NPMC_COOKIE_SECURE=true
NPMC_PROXY_HOPS=1

NPMC_HANDOFF_WHATSAPP=+919666111097
NPMC_HANDOFF_EMAIL=support@npmediconnect.com
EOF
  echo "    Generated admin password: $ADMIN_PW"
  echo "    (also saved in $APP_DIR/.env)"
fi

mkdir -p "$APP_DIR/data"
chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chmod 600 "$APP_DIR/.env"          # secrets and the report-encryption key
chmod 700 "$APP_DIR/data"          # encrypted patient reports

echo "==> Installing systemd service"
sed "s|__APP_DIR__|$APP_DIR|g; s|__APP_USER__|$APP_USER|g" \
  "$SRC_DIR/deploy/npmediconnect.service" > /etc/systemd/system/npmediconnect.service

echo "==> Configuring Caddy for $DOMAIN"
sed "s|__DOMAIN__|$DOMAIN|g" "$SRC_DIR/deploy/Caddyfile" > /etc/caddy/Caddyfile

systemctl daemon-reload
systemctl enable --now npmediconnect
systemctl restart caddy

echo
echo "============================================================"
if grep -q '^ANTHROPIC_API_KEY=$' "$APP_DIR/.env"; then
  echo "  ONE STEP LEFT — the app is installed but has no API key."
  echo
  echo "    sudo nano $APP_DIR/.env        # paste ANTHROPIC_API_KEY (and OPENAI_API_KEY)"
  echo "    sudo systemctl restart npmediconnect"
else
  echo "  Done."
fi
echo
echo "  Widget tag to paste into Hostinger:"
echo "    <script src=\"https://$DOMAIN/widget.js\" defer></script>"
echo
echo "  Admin dashboard:  https://$DOMAIN/admin"
echo "  Health check:     https://$DOMAIN/health"
echo "  Logs:             sudo journalctl -u npmediconnect -f"
echo "============================================================"
