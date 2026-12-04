#!/usr/bin/env bash
# Build the upload bundle on the build machine:  bash radar/deploy/package.sh [--with-db]
# Output: radar/dist/radar-bundle.tgz with engine/, web/, deploy/. With --with-db it also holds a
# consistent snapshot of jobs.db (SQLite backup API, safe while a crawl is writing); without it the
# database travels separately (python engine/db.py slim, then scp; see DEPLOY.md). No secrets.
set -euo pipefail
cd "$(dirname "$0")/.."            # radar/
OUT=dist; STAGE="$OUT/radar"
rm -rf "$STAGE"; mkdir -p "$STAGE/data"
cp -r engine web deploy "$STAGE/"
rm -rf "$STAGE/engine/data"
find "$STAGE" -name "__pycache__" -type d -prune -exec rm -rf {} +
find "$STAGE" \( -name "*.env" -o -name "*.pem" -o -name "*.json.key" -o -name "cert.pem" \) -delete
if [[ "${1:-}" == "--with-db" && -f engine/data/jobs.db ]]; then
  PYBIN="$(command -v python3 || command -v python)"
  "$PYBIN" - "$STAGE/data/jobs.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:engine/data/jobs.db?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[1])
src.backup(dst)
dst.execute("PRAGMA journal_mode=WAL")
dst.close(); src.close()
PY
fi
tar -C "$OUT" -czf "$OUT/radar-bundle.tgz" radar
rm -rf "$STAGE"
ls -l "$OUT/radar-bundle.tgz"
