"""Backfill company_name (and the company part of dedupe_key) for jobs already stored.

  python names.py --db data/jobs.db            # back up, then update open jobs in place
  python names.py --db data/jobs.db --dry-run  # only report what would change
  python names.py --all                        # closed jobs too
  python names.py --fetch-names 200            # first read up to 200 missing Ashby/Lever board
                                               # names from their hosted pages (1 req/s, robots)

Name priority (same as a new crawl, display_names.display_name):
  1. Workday: curated brand for the tenant (display_names.WORKDAY_NAMES).
  2. companies.name for that board when it came from the YC list (yc_slug set).
  3. companies.board_name (Greenhouse board name, Ashby organization, Lever page title).
  4. The stored name, when it is a real name (a Workday legal entity loses its code prefix).
  5. The slug made readable ("acme-labs" -> "Acme Labs").
A trailing "Careers" / "- Jobs" is dropped from board titles ("HackerRank Careers" -> "HackerRank").

dedupe_key is "norm_company(name)|norm_title|scope". The company part is recomputed from the new
name, exactly as build_job would on the next crawl, so the stored key matches what a re-crawl
writes. Rows already merged stay merged: merges live in job_sources and are never undone here.
Idempotent: a second run changes nothing. Short transactions (500 rows), busy timeout 60 s.
"""
import argparse
import os
import shutil
import sqlite3
import sys
import time

import db as dbm
from display_names import display_name
from textutil import norm_company

BATCH = 500


def known_names(con):
    """{(ats, slug): name} from `companies`: the YC name first, else the board name."""
    out = {}
    for a, s, yc_slug, name, board in con.execute(
            "SELECT ats, slug, yc_slug, name, board_name FROM companies WHERE status = 'found' "
            "AND ats != 'workday'"):
        best = (name if yc_slug and name else None) or board
        if best and best.strip():
            out[(a, s)] = best
    return out


def resolve(source, slug, current, known):
    if source != "workday" and (source, slug) in known:
        return display_name(source, slug, known[(source, slug)])
    return display_name(source, slug, current)


def fetch_board_names(con, limit, log=print):
    """Read the company name of found Ashby/Lever boards that have none (one GET each)."""
    from net import Client
    from sources import ashby, lever
    mods = {"ashby": ashby, "lever": lever}
    rows = con.execute("SELECT ats, slug FROM companies WHERE ats IN ('ashby', 'lever') AND status = 'found' "
                       "AND (name IS NULL OR name = '') AND (board_name IS NULL OR board_name = '') "
                       "LIMIT ?", (limit,)).fetchall()
    client, n = Client(), 0
    for ats, slug in rows:
        try:
            name = mods[ats].board_name(slug, client)
        except Exception as e:  # one bad page must not stop the backfill
            log(f"  {ats}:{slug}: {type(e).__name__}: {e}")
            continue
        if name:
            with con:
                con.execute("UPDATE companies SET board_name = ? WHERE ats = ? AND slug = ? "
                            "AND (board_name IS NULL OR board_name = '')", (name, ats, slug))
            n += 1
        log(f"  {ats}:{slug} -> {name!r}")
    log(f"board names read: {n} of {len(rows)}")
    return n


def new_dedupe_key(old_key, name):
    rest = (old_key or "").split("|", 1)
    return f"{norm_company(name)}|{rest[1]}" if len(rest) == 2 else old_key


def plan(con, only_open=True):
    """Yield (id, old_name, new_name, new_dedupe_key) for rows that change."""
    known = known_names(con)
    where = "WHERE is_open = 1" if only_open else ""
    cur = con.execute(f"SELECT id, source, company_slug, company_name, dedupe_key FROM jobs {where}")
    for jid, source, slug, name, dk in cur:
        new = resolve(source, slug, name, known)
        ndk = new_dedupe_key(dk, new)
        if new != name or ndk != dk:
            yield jid, name, new, ndk


def top_names(con, n=30):
    return con.execute("SELECT company_name, COUNT(*) c FROM jobs WHERE is_open = 1 "
                       "GROUP BY company_name ORDER BY c DESC, company_name LIMIT ?", (n,)).fetchall()


def backup(path):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = os.path.join(os.path.dirname(os.path.abspath(path)), f"jobs.pre-names-{stamp}.db")
    src = sqlite3.connect(path, timeout=60)
    try:
        out = sqlite3.connect(dst)
        with out:
            src.backup(out)  # consistent copy even with a crawler writing (WAL)
        out.close()
    finally:
        src.close()
    return dst


def run(con, only_open=True, dry_run=False, log=print):
    changes = list(plan(con, only_open))  # small tuples; the read cursor is closed before writing
    if dry_run:
        return changes
    for i in range(0, len(changes), BATCH):
        chunk = changes[i:i + BATCH]
        with con:
            con.executemany("UPDATE jobs SET company_name = ?, dedupe_key = ? WHERE id = ?",
                            [(new, ndk, jid) for jid, _, new, ndk in chunk])
    log(f"updated {len(changes)} jobs")
    return changes


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=dbm.DEFAULT_DB)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--all", action="store_true", help="closed jobs too")
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--fetch-names", type=int, default=0, metavar="N",
                    help="read up to N missing Ashby/Lever board names first (network)")
    a = ap.parse_args()
    if not a.dry_run and not a.no_backup and os.path.exists(a.db):
        print("backup:", backup(a.db))
    con = dbm.connect(a.db)
    if a.fetch_names:
        fetch_board_names(con, a.fetch_names)
    before = top_names(con, a.top)
    changes = run(con, not a.all, a.dry_run)
    pairs = {}
    for _, old, new, _ in changes:
        if old != new:
            pairs[(old, new)] = pairs.get((old, new), 0) + 1
    print(f"{len(changes)} rows {'would change' if a.dry_run else 'changed'}; "
          f"{len(pairs)} distinct renames")
    for (old, new), n in sorted(pairs.items(), key=lambda kv: -kv[1])[:60]:
        print(f"  {n:5d}  {old!r} -> {new!r}")
    if not a.dry_run:
        after = top_names(con, a.top)
        print(f"\ntop {a.top} before | after")
        for i in range(max(len(before), len(after))):
            b = f"{before[i][0]} ({before[i][1]})" if i < len(before) else ""
            f = f"{after[i][0]} ({after[i][1]})" if i < len(after) else ""
            print(f"  {i + 1:2d}. {b:45s} | {f}")


if __name__ == "__main__":
    main()
