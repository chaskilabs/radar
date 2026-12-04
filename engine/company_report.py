"""Per-company transparency report from open jobs: aggregate, derived data only (no description text).

    python company_report.py --db data/jobs.db --out data/company_report.json [--min-jobs 5]

Per company (source + board slug) with at least --min-jobs open jobs: open jobs, % stating who can
apply (eligibility_scope != 'unknown'), % with published salary, median days open, % open more than
60 days, % labelled ghost (job_quality, when quality.py has run), languages, last seen. Plus global
medians across the listed companies for comparison (sector-free) and job-level totals.

Read only: never writes to the database.
"""
import argparse
import datetime as _dt
import json
import os
import sqlite3
import sys
from collections import Counter

from quality import opened_day, GHOST_OPEN_DAYS

METRICS = ("pct_eligibility_stated", "pct_salary_published", "median_days_open", "pct_open_over_60d",
           "pct_ghost")


def median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    n = len(xs)
    m = xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2
    return round(m, 1)


def pct(k, n):
    return round(100.0 * k / n, 1) if n else None


def company_stats(rows, today):
    """rows: iterable of dicts with company_name, eligibility_scope, salary_min, salary_max,
    posted_at, first_seen, posted_precision, last_seen, lang (or None), ghost (or None).
    today: date ordinal. Pure function."""
    n = elig = sal = over60 = ghost = ghost_known = 0
    days, langs, names = [], Counter(), Counter()
    last_seen = None
    for r in rows:
        n += 1
        names[r.get("company_name") or ""] += 1
        if (r.get("eligibility_scope") or "unknown") != "unknown":
            elig += 1
        if r.get("salary_min") is not None or r.get("salary_max") is not None:
            sal += 1
        od = opened_day(r.get("posted_at"), r.get("first_seen"), r.get("posted_precision"))
        if od is not None:
            d = max(0, today - od)
            days.append(d)
            if d > GHOST_OPEN_DAYS:
                over60 += 1
        if r.get("ghost") is not None:
            ghost_known += 1
            ghost += 1 if r["ghost"] else 0
        if r.get("lang"):
            langs[r["lang"]] += 1
        ls = r.get("last_seen")
        if ls and (last_seen is None or ls > last_seen):
            last_seen = ls
    names.pop("", None)
    return {
        "name": names.most_common(1)[0][0] if names else None,
        "open_jobs": n,
        "pct_eligibility_stated": pct(elig, n),
        "pct_salary_published": pct(sal, n),
        "median_days_open": median(days),
        "pct_open_over_60d": pct(over60, len(days)),
        "pct_ghost": pct(ghost, ghost_known) if ghost_known else None,
        "languages": dict(langs.most_common()),
        "last_seen": last_seen,
    }


def global_medians(companies):
    return {m: median([c[m] for c in companies]) for m in METRICS}


def build(con, min_jobs=5, today=None):
    today = today or _dt.datetime.now(_dt.timezone.utc).date().toordinal()
    con.row_factory = sqlite3.Row
    has_q = bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_quality'").fetchone())
    qcols = "q.lang, q.ghost" if has_q else "NULL AS lang, NULL AS ghost"
    qjoin = "LEFT JOIN job_quality q ON q.job_id = j.id" if has_q else ""
    sql = (f"SELECT j.source, j.company_slug, j.company_name, j.eligibility_scope, j.salary_min, j.salary_max, "
           f"j.posted_at, j.first_seen, j.posted_precision, j.last_seen, {qcols} "
           f"FROM jobs j {qjoin} WHERE j.is_open=1 ORDER BY j.source, j.company_slug")
    companies, cur_key, buf = [], None, []
    totals = Counter()

    def flush():
        if cur_key and len(buf) >= min_jobs:
            s = company_stats(buf, today)
            companies.append({"source": cur_key[0], "slug": cur_key[1], **s})

    for r in con.execute(sql):
        key = (r["source"], r["company_slug"])
        if key != cur_key:
            flush()
            cur_key, buf = key, []
        d = dict(r)
        buf.append(d)
        totals["jobs"] += 1
        totals["elig"] += (d["eligibility_scope"] or "unknown") != "unknown"
        totals["salary"] += d["salary_min"] is not None or d["salary_max"] is not None
    flush()
    con.row_factory = None
    companies.sort(key=lambda c: (-c["open_jobs"], c["source"], c["slug"]))
    return {
        "generated_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "min_jobs": min_jobs,
        "n_companies": len(companies),
        "global_median_across_companies": global_medians(companies),
        "all_open_jobs": {"jobs": totals["jobs"], "pct_eligibility_stated": pct(totals["elig"], totals["jobs"]),
                          "pct_salary_published": pct(totals["salary"], totals["jobs"])},
        "notes": "Aggregates over open jobs on each company's own ATS board. days open = today minus the "
                 "earlier of posted_at and first_seen. pct_ghost needs quality.py; null when not run.",
        "companies": companies,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="data/jobs.db")
    ap.add_argument("--out", default="data/company_report.json")
    ap.add_argument("--min-jobs", type=int, default=5)
    a = ap.parse_args(argv)
    con = sqlite3.connect(a.db, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    rep = build(con, a.min_jobs)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    tmp = a.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    os.replace(tmp, a.out)
    print(f"{rep['n_companies']} companies -> {a.out}")
    print(json.dumps(rep["global_median_across_companies"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
