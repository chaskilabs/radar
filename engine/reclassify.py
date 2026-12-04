"""Re-run the eligibility classifier over rows already in the DB, without network.

Inputs come from what is stored: location_raw (split on " | ", as build_job joined it), title,
description_text and workplace. Country hints from the ATS (Workday requisition country, Lever
country, ...) are not stored, so only rows the new rules can change are re-classified:
  - rows whose evidence quotes the title (the title decided the old result),
  - rows with scope unknown (no hint was applied to them, so nothing is lost),
  - rows with region AMER (AMER always needs review).
Every other row keeps its stored classification; a re-crawl re-classifies it with full inputs.
Workable rows are skipped: their hidden-location anchor is not recoverable from the stored row.
Text fields are also repaired for mojibake (UTF-8 read as cp1252/latin-1).

  python reclassify.py              # write changes (copies the DB to data/jobs.pre-reclassify-<time>.db first)
  python reclassify.py --dry-run    # report only
  python reclassify.py --country PE # country for the filter count (default PE)
"""
import argparse
import json
import os
import shutil
import sqlite3
import sys

import classify
from textutil import fix_mojibake, norm_company, norm_title

DEFAULT_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "jobs.db")
TEXT_FIELDS = ("title", "company_name", "department", "location_raw", "description_text")


def _lst(v):
    try:
        x = json.loads(v or "[]")
        return x if isinstance(x, list) else []
    except ValueError:
        return []


def selected(row):
    """True when the new title/AMER rules can change this row and its inputs are recoverable."""
    if row["source"] == "workable":
        return False
    pieces = [p.strip() for p in (row["evidence"] or "").split(" || ")]
    title = (row["title"] or "").strip()
    return bool((title and title in pieces) or row["eligibility_scope"] in (None, "unknown")
                or "AMER" in _lst(row["eligibility_regions"]))


def reclassify_row(row):
    title = fix_mojibake((row["title"] or "").strip())
    desc = fix_mojibake(row["description_text"] or "")
    loc_raw = fix_mojibake(row["location_raw"])
    locs = [x.strip() for x in (loc_raw or "").split(" | ") if x.strip()]
    wp = row["workplace"] if row["workplace"] in ("remote", "hybrid", "onsite") else None
    return classify.classify(workplace=wp, locations=locs, title=title, description=desc)


def eligible_count(con, country):
    n = 0
    for r in con.execute("SELECT eligibility_scope, eligibility_countries, eligibility_regions, needs_review, "
                         "evidence FROM jobs WHERE is_open=1"):
        if classify.eligible_for(dict(r), country):
            n += 1
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--country", default="PE")
    a = ap.parse_args(argv)
    cc = a.country.upper()

    con = sqlite3.connect(a.db, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    before_cc = eligible_count(con, cc)
    before_global = con.execute("SELECT COUNT(*) FROM jobs WHERE is_open=1 AND eligibility_scope='global'").fetchone()[0]

    rows = con.execute("SELECT * FROM jobs").fetchall()
    updates, text_fixes, scope_changed, field_changed = [], [], 0, 0
    transitions = {}
    for row in rows:
        fixed = {k: fix_mojibake(row[k]) for k in TEXT_FIELDS if row[k] and fix_mojibake(row[k]) != row[k]}
        if fixed:
            text_fixes.append((row["id"], fixed))
        if not selected(row):
            continue
        c = reclassify_row(row)
        new = {
            "eligibility_scope": c["eligibility_scope"],
            "eligibility_countries": json.dumps(c["eligibility_countries"]),
            "eligibility_regions": json.dumps(c["eligibility_regions"]),
            "evidence": c["evidence"],
            "needs_review": int(bool(c["needs_review"])),
            "workplace": c["workplace"],
        }
        old = {
            "eligibility_scope": row["eligibility_scope"],
            "eligibility_countries": json.dumps(_lst(row["eligibility_countries"])),
            "eligibility_regions": json.dumps(_lst(row["eligibility_regions"])),
            "evidence": row["evidence"],
            "needs_review": int(bool(row["needs_review"])),
            "workplace": row["workplace"],
        }
        if new == old:
            continue
        field_changed += 1
        if new["eligibility_scope"] != old["eligibility_scope"]:
            scope_changed += 1
            if row["is_open"]:
                k = (old["eligibility_scope"], new["eligibility_scope"])
                transitions[k] = transitions.get(k, 0) + 1
        scope_key = "global" if c["eligibility_scope"] == "global" else \
            ",".join(c["eligibility_countries"] + c["eligibility_regions"]) or "unknown"
        title = fixed.get("title", row["title"])
        new["dedupe_key"] = f"{norm_company(fixed.get('company_name', row['company_name']))}|{norm_title(title)}|{scope_key}"
        updates.append((row["id"], new))

    print(f"rows: {len(rows)}  re-classified (changed): {field_changed}  scope changed: {scope_changed}  "
          f"text repaired (mojibake): {len(text_fixes)}")
    for (o, n), k in sorted(transitions.items(), key=lambda x: -x[1]):
        print(f"  open rows {o} -> {n}: {k}")

    if not a.dry_run and (updates or text_fixes):
        import time
        backup = os.path.join(os.path.dirname(os.path.abspath(a.db)),
                              time.strftime("jobs.pre-reclassify-%Y%m%d-%H%M%S.db"))
        bk = sqlite3.connect(backup)
        con.backup(bk)
        bk.close()
        print("backup:", backup)
        with con:
            for jid, new in updates:
                cols = ",".join(f"{k}=?" for k in new)
                con.execute(f"UPDATE jobs SET {cols} WHERE id=?", list(new.values()) + [jid])
            for jid, fixed in text_fixes:
                cols = ",".join(f"{k}=?" for k in fixed)
                con.execute(f"UPDATE jobs SET {cols} WHERE id=?", list(fixed.values()) + [jid])
        after_cc = eligible_count(con, cc)
        g = con.execute("SELECT id, title, location_raw, evidence FROM jobs WHERE is_open=1 "
                        "AND eligibility_scope='global' ORDER BY id").fetchall()
    else:
        # dry run: count on the would-be rows
        new_by_id = dict(updates)
        after_cc, g = 0, []
        for r in con.execute("SELECT * FROM jobs WHERE is_open=1"):
            d = dict(r)
            d.update(new_by_id.get(d["id"], {}))
            after_cc += classify.eligible_for(d, cc)
            if d["eligibility_scope"] == "global":
                g.append((d["id"], d["title"], d["location_raw"], d["evidence"]))
    print(f"open global rows: {before_global} -> {len(g)}")
    for r in g:
        print(f"  {r[0]} | {r[1]} | location={r[2]!r} | evidence={r[3]!r}")
    print(f"eligible_for(job, {cc!r}) over open rows: {before_cc} -> {after_cc}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
