#!/usr/bin/env bash
# Daily consistent snapshot of /var/lib/radar/jobs.db (SQLite online backup API, safe while the
# crawl writes), gzip -1, keep the newest 4 (7 did not fit the 19 GB disk). Runs as user radar from radar-backup.service.
#
# The snapshot is first written uncompressed (about the size of the database) and then gzipped, so the
# disk needs roughly 1.35 x the database size free. A full disk takes the website down too (2026-12-10:
# two failed runs left 2.8 GB of temp files and every query returned 503), hence:
#   - leftovers of earlier failed runs are removed first (they are never valid backups);
#   - temp files are removed on any exit, including failures;
#   - the run is skipped, loudly, when there is not enough free space instead of filling the disk.
set -euo pipefail
DB="${DB:-/var/lib/radar/jobs.db}"
DIR="${DIR:-/var/lib/radar/backups}"
KEEP="${KEEP:-4}"
mkdir -p "$DIR"

rm -f "$DIR"/.jobs-*.db "$DIR"/.jobs-*.db-shm "$DIR"/.jobs-*.db-wal "$DIR"/.jobs-*.db-journal "$DIR"/*.part

STAMP=$(date -u +%Y%m%d-%H%M)
TMP="$DIR/.jobs-$STAMP.db"
PART="$DIR/jobs-$STAMP.db.gz.part"
trap 'rm -f "$TMP" "$TMP-shm" "$TMP-wal" "$TMP-journal" "$PART"' EXIT

NEED=$(( $(stat -c %s "$DB") * 135 / 100 + 300 * 1024 * 1024 ))
AVAIL=$(df -B1 --output=avail "$DIR" | tail -n 1 | tr -d ' ')
if [ "$AVAIL" -lt "$NEED" ]; then
    echo "radar-backup: SKIPPED, only $((AVAIL / 1048576)) MB free and $((NEED / 1048576)) MB needed. Free disk space or lower KEEP." >&2
    exit 75
fi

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
gzip -1 -c "$TMP" > "$PART"
mv "$PART" "$DIR/jobs-$STAMP.db.gz"
rm -f "$TMP"
ls -1t "$DIR"/jobs-*.db.gz | tail -n +$((KEEP + 1)) | xargs -r rm -f
ls -lh "$DIR"
