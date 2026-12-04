"""Counts over the jobs table (open jobs only unless --all).

Usage: python stats.py [--db data/jobs.db] [--all] [--top 10]
"""
import argparse
import sys
import json
from collections import Counter

import db as dbm


def pct(a, b):
    return f"{100.0 * a / b:.1f}%" if b else "0%"


def median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def report(con, only_open=True, top=10):
    where = "WHERE is_open=1" if only_open else ""
    AND = "AND" if where else "WHERE"
    total = con.execute(f"SELECT COUNT(*) FROM jobs {where}").fetchone()[0]
    lines = [f"jobs: {total} ({'open' if only_open else 'all'}, one row per job after dedupe)"]

    comp = con.execute("SELECT ats, COUNT(*) FROM companies WHERE status='found' AND ats!='none' "
                       "GROUP BY ats ORDER BY 2 DESC").fetchall()
    probed = con.execute("SELECT COUNT(DISTINCT yc_slug) FROM companies WHERE yc_slug IS NOT NULL").fetchone()[0]
    lines.append(f"companies probed (YC): {probed}; boards found: " + ", ".join(f"{a} {n}" for a, n in comp))
    census = con.execute("SELECT ats, COUNT(*), SUM(jobs_count), MAX(crawl_status) FROM companies "
                         "WHERE status='census' GROUP BY ats").fetchall()
    for a, n, j, why in census:
        lines.append(f"census only: {a} {n} companies, {j} job urls ({why})")
    fails = con.execute("SELECT ats, crawl_status, COUNT(*) FROM companies WHERE crawl_status IS NOT NULL "
                        "AND crawl_status NOT IN ('ok', 'partial') AND status != 'census' "
                        "GROUP BY 1, 2 ORDER BY 3 DESC").fetchall()
    if fails:
        lines.append("board fetch failures: " + ", ".join(f"{a} '{s}' {n}" for a, s, n in fails))
    part = con.execute("SELECT ats, COUNT(*) FROM companies WHERE crawl_status='partial' GROUP BY 1").fetchall()
    if part:
        lines.append("partial boards (capped, nothing closed): " + ", ".join(f"{a} {n}" for a, n in part))

    swhere = "WHERE is_open=1" if only_open else ""
    rows = con.execute(f"SELECT source, COUNT(*), SUM(source_id = job_id) FROM job_sources {swhere} "
                       f"GROUP BY 1 ORDER BY 2 DESC").fetchall()
    lines.append("\nlistings by source (all, kept as primary row, merged into another source's row):")
    lines += [f"  {s:12s} {n:7d}  primary {p:7d}  merged {n - p:5d}" for s, n, p in rows]
    multi = con.execute(f"SELECT COUNT(*) FROM (SELECT job_id FROM job_sources {swhere} GROUP BY job_id "
                        f"HAVING COUNT(*) > 1)").fetchone()[0]
    lines.append(f"jobs listed by 2+ sources: {multi}")

    for col in ("source", "workplace", "eligibility_scope", "distribution", "posted_precision"):
        rows = con.execute(f"SELECT COALESCE({col}, '?'), COUNT(*) FROM jobs {where} GROUP BY 1 ORDER BY 2 DESC").fetchall()
        lines.append(f"\nby {col}:")
        lines += [f"  {k:12s} {n:7d}  {pct(n, total)}" for k, n in rows]

    rev = con.execute(f"SELECT COUNT(*) FROM jobs {where} {AND} needs_review=1").fetchone()[0]
    lines.append(f"\nneeds_review: {rev} of {total} = {pct(rev, total)}")
    rows = con.execute(f"SELECT workplace, COUNT(*), SUM(needs_review) FROM jobs {where} GROUP BY 1").fetchall()
    lines += [f"  {w:8s} review {r or 0}/{n} = {pct(r or 0, n)}" for w, n, r in rows]
    rows = con.execute(f"SELECT source, COUNT(*), SUM(needs_review) FROM jobs {where} GROUP BY 1 ORDER BY 2 DESC").fetchall()
    lines += [f"  {s:10s} review {r or 0}/{n} = {pct(r or 0, n)}" for s, n, r in rows]

    cc, rc = Counter(), Counter()
    for cs, rs in con.execute(f"SELECT eligibility_countries, eligibility_regions FROM jobs {where}"):
        cc.update(json.loads(cs or "[]"))
        rc.update(json.loads(rs or "[]"))
    lines.append("\ntop countries: " + ", ".join(f"{k} {v}" for k, v in cc.most_common(top)))
    lines.append("regions: " + ", ".join(f"{k} {v}" for k, v in rc.most_common()))

    sal = con.execute(f"SELECT salary_period, COUNT(*) FROM jobs {where} {AND} "
                      "salary_min IS NOT NULL GROUP BY 1").fetchall()
    lines.append("with salary: " + ", ".join(f"{p} {n}" for p, n in sal))

    # freshness: hours_since_posted (now - posted_at) and found_after_hours (first_seen - posted_at)
    vwhere = where.replace("is_open", "jobs_v.is_open") if where else ""
    lines.append("\nfreshness by source (median hours since posted; found-after only for jobs that appeared "
                 "after the board's first crawl, exact timestamps):")
    srcs = [r[0] for r in con.execute(f"SELECT DISTINCT source FROM jobs {where}")]
    for s in sorted(srcs):
        hs = [r[0] for r in con.execute(f"SELECT hours_since_posted FROM jobs_v {vwhere} {AND if vwhere else 'WHERE'} "
                                        "source=? AND posted_precision != 'unknown'", (s,))]
        lag = [r[0] for r in con.execute(f"SELECT found_after_hours FROM jobs_v {vwhere} {AND if vwhere else 'WHERE'} "
                                         "source=? AND posted_precision='exact' AND new_since_first_crawl=1", (s,))]
        m1, m2 = median(hs), median(lag)
        m1 = round(m1, 1) if m1 is not None else None
        m2 = round(m2, 1) if m2 is not None else None
        lines.append(f"  {s:10s} dated {len(hs):6d}  median age {m1 if m1 is not None else '-':>8}h  "
                     f"new {len(lag):5d}  median found-after {m2 if m2 is not None else '-'}h")

    lines.append(f"\ntop {top} location strings in needs_review:")
    rows = con.execute(f"SELECT COALESCE(location_raw, '(empty)'), COUNT(*) FROM jobs {where} "
                       f"{AND} needs_review=1 GROUP BY 1 ORDER BY 2 DESC LIMIT ?", (top,)).fetchall()
    lines += [f"  {n:5d}  {loc[:100]}" for loc, n in rows]
    return "\n".join(lines)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console is cp1252
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=dbm.DEFAULT_DB)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--top", type=int, default=10)
    a = ap.parse_args()
    print(report(dbm.connect(a.db), not a.all, a.top))


if __name__ == "__main__":
    main()
