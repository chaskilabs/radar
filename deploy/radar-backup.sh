#!/usr/bin/env bash
# Daily consistent snapshot of /var/lib/radar/jobs.db (SQLite online backup API, safe while the
# crawl writes), gzip -1, keep the newest 7. Runs as user radar from radar-backup.service.
set -euo pipefail
DB=/var/lib/radar/jobs.db
DIR=/var/lib/radar/backups
KEEP=7
mkdir -p "$DIR"
STAMP=$(date -u +%Y%m%d-%H%M)
TMP="$DIR/.jobs-$STAMP.db"
python3 -I -B - "$DB" "$TMP" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=60)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst, pages=4096)
ok = dst.execute("PRAGMA quick_check").fetchone()[0]
dst.close(); src.close()
if ok != "ok":
    sys.exit("quick_check failed: %s" % ok)
PY
gzip -1 -c "$TMP" > "$DIR/jobs-$STAMP.db.gz.part"
mv "$DIR/jobs-$STAMP.db.gz.part" "$DIR/jobs-$STAMP.db.gz"
rm -f "$TMP"
ls -1t "$DIR"/jobs-*.db.gz | tail -n +$((KEEP + 1)) | xargs -r rm -f
ls -lh "$DIR"
