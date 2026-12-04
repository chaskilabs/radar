#!/usr/bin/env bash
# radar setup for the existing Ireland EC2 (Ubuntu). Run ONCE as root from the unpacked bundle:
#   sudo bash /tmp/radar/deploy/setup.sh /tmp/radar
# Idempotent: safe to re-run for code updates (it never overwrites the DB, radar.env or the tunnel config).
# It installs files and units but does NOT start anything; DEPLOY.md says when to start each service.
# It only touches radar paths and the cloudflared package. No other service on the box is referenced.
set -euo pipefail

SRC="${1:-}"
if [[ $EUID -ne 0 ]]; then echo "run with sudo" >&2; exit 1; fi
if [[ -z "$SRC" || ! -f "$SRC/web/server.py" || ! -f "$SRC/engine/crawl.py" ]]; then
  echo "usage: sudo bash setup.sh /path/to/unpacked/radar  (folder with engine/, web/, deploy/)" >&2; exit 1
fi

echo "== packages: python3, sqlite3, cloudflared (official Cloudflare apt repo)"
export DEBIAN_FRONTEND=noninteractive
if ! command -v python3 >/dev/null 2>&1 || ! command -v curl >/dev/null 2>&1; then
  apt-get update -q
  apt-get install -y -q python3 curl ca-certificates
fi
# sqlite3 CLI is not needed (Python's sqlite3 module is used); this box's apt has unrelated broken deps.
if ! command -v cloudflared >/dev/null 2>&1; then
  install -d -m 0755 /usr/share/keyrings
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
  echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main" \
    > /etc/apt/sources.list.d/cloudflared.list
  apt-get update -q
  apt-get install -y -q cloudflared
fi
cloudflared --version

echo "== user radar (system, no shell, no login)"
if ! id radar >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/radar --no-create-home --shell /usr/sbin/nologin radar
fi

echo "== code to /opt/radar (root-owned, read-only for radar)"
STAGE="$(mktemp -d /opt/.radar-stage.XXXXXX)"
chmod 0755 "$STAGE"
cp -r "$SRC/engine" "$SRC/web" "$STAGE/"
install -d "$STAGE/deploy" && cp "$SRC/deploy/radar-backup.sh" "$STAGE/deploy/"
rm -rf "$STAGE/engine/data" "$STAGE"/engine/__pycache__ "$STAGE"/engine/*/__pycache__ \
       "$STAGE"/web/__pycache__ "$STAGE"/web/*/__pycache__
chown -R root:root "$STAGE"
find "$STAGE" -type d -exec chmod 0755 {} +
find "$STAGE" -type f -exec chmod 0644 {} +
rm -rf /opt/radar.old
if [[ -d /opt/radar ]]; then mv /opt/radar /opt/radar.old; fi
mv "$STAGE" /opt/radar
rm -rf /opt/radar.old

echo "== data dir /var/lib/radar (owned by radar)"
install -d -o radar -g radar -m 0750 /var/lib/radar
if [[ ! -f /var/lib/radar/jobs.db && -f "$SRC/data/jobs.db" ]]; then
  install -o radar -g radar -m 0640 "$SRC/data/jobs.db" /var/lib/radar/jobs.db
  echo "   seeded jobs.db from bundle"
fi

echo "== /etc/radar/radar.env (kept if it exists)"
install -d -o root -g radar -m 0750 /etc/radar
if [[ ! -f /etc/radar/radar.env ]]; then
  install -o root -g radar -m 0640 "$SRC/deploy/radar.env.example" /etc/radar/radar.env
fi

echo "== cloudflared config template (kept if it exists)"
install -d -o root -g root -m 0755 /etc/cloudflared
if [[ ! -f /etc/cloudflared/config.yml ]]; then
  install -o root -g root -m 0644 "$SRC/deploy/cloudflared-config.yml" /etc/cloudflared/config.yml
fi
install -d -m 0755 /etc/systemd/system/cloudflared.service.d
install -m 0644 "$SRC/deploy/cloudflared-limits.conf" /etc/systemd/system/cloudflared.service.d/radar-limits.conf

echo "== systemd units (installed, not started)"
for u in radar-web.service radar-crawl.service radar-crawl.timer radar-backup.service radar-backup.timer; do
  install -m 0644 "$SRC/deploy/$u" "/etc/systemd/system/$u"
done
systemctl daemon-reload

echo "== self-check"
sudo -u radar python3 -I -B -c "import sqlite3,sys; sys.path.insert(0,'/opt/radar/web'); import queries" \
  && echo "   web imports ok"
[[ -f /var/lib/radar/jobs.db ]] && sudo -u radar python3 -I -B -c \
  "import sqlite3; c=sqlite3.connect('file:/var/lib/radar/jobs.db?mode=ro', uri=True); print(c.execute('SELECT COUNT(*) FROM jobs WHERE is_open=1').fetchone()[0], 'open jobs')" || true
free -m
echo "done. Next steps: DEPLOY.md, paso 4 (tunnel)."
