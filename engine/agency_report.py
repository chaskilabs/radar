"""Report (never excludes anything): boards that look like agencies, staffing firms or reposters.

For each board with open jobs it counts, on the stored title + description:
  - agency language: "our client is ...", "for one of our clients", "hiring for our client",
    "on behalf of a partner company", "nuestro cliente ...", "para un cliente", "nosso cliente", ...
  - repetition: open jobs per distinct title (a board posting one title 20 times is a reposter).
Review the top of the list by hand; exclude with evidence in policy.EXCLUDED_BOARDS (or
`crawl.py --exclude ats:slug --reason ...`). Boards already excluded are skipped.

Read-only: opens the database with mode=ro.
  python agency_report.py                       # boards with >= 10 open jobs, top 40
  python agency_report.py --min-jobs 5 --top 100 --min-share 0.2
"""
import argparse
import re
import sqlite3
import sys

import db as dbm

# Strong phrases only: words like "staffing", "headhunter" or "Talent Partner" mostly appear in
# employer disclaimers ("we do not accept resumes from staffing agencies") and in-house recruiter
# titles, so they are not counted.
AGENCY_RX = re.compile(
    r"\b(?:our client (?:is|are|has|was)\b|our client,|for (?:a|one of our) clients?\b(?! (?:portfolio|base|list|needs))|"
    r"(?:hiring|recruiting|searching|looking) (?:\w+ )?(?:for|on behalf of) (?:our|a|one of our) (?:client|partner)|"
    r"on behalf of (?:our|a|one of our) (?:client|partner compan)|listed on behalf of|client of ours|"
    r"nuestro cliente(?:,| es| se| busca| est)|para (?:un|una|nuestro) (?:importante )?cliente\b|"
    r"en nombre de (?:nuestro|un) cliente|nosso cliente|para (?:um|uma|nosso) cliente\b)", re.I)


def board_rows(con, min_jobs):
    return con.execute(
        "SELECT j.source, j.company_slug, MAX(j.company_name), COUNT(*), COUNT(DISTINCT lower(j.title)) "
        "FROM jobs j WHERE j.is_open=1 GROUP BY j.source, j.company_slug HAVING COUNT(*) >= ? "
        "ORDER BY COUNT(*) DESC", (min_jobs,)).fetchall()


def scan_board(con, source, slug, max_rows=2000):
    """(rows with agency language, one quote) for one board; reads at most max_rows jobs."""
    hits, quote = 0, None
    for title, desc in con.execute("SELECT title, description_text FROM jobs WHERE is_open=1 AND source=? "
                                   "AND company_slug=? LIMIT ?", (source, slug, max_rows)):
        text = f"{title or ''} {desc or ''}"
        m = AGENCY_RX.search(text)
        if m:
            hits += 1
            if quote is None:
                quote = " ".join(text[max(0, m.start() - 80):m.end() + 80].split())
    return hits, quote


def report(con, min_jobs=10, top=40, min_share=0.25, min_repeat=3.0):
    excluded = {(a, s) for a, s in con.execute("SELECT ats, slug FROM companies WHERE status='excluded'")}
    out = []
    for source, slug, name, n, distinct in board_rows(con, min_jobs):
        if (source, slug) in excluded:
            continue
        hits, quote = scan_board(con, source, slug)
        scanned = min(n, 2000)
        share = hits / scanned if scanned else 0.0
        repeat = n / max(1, distinct)
        if (share >= min_share and hits >= 5) or repeat >= min_repeat:
            out.append((share, repeat, source, slug, name, n, distinct, hits, quote))
    out.sort(key=lambda r: (-r[0], -r[1]))
    return out[:top]


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=dbm.DEFAULT_DB)
    ap.add_argument("--min-jobs", type=int, default=10)
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--min-share", type=float, default=0.25, help="share of jobs with agency language")
    ap.add_argument("--min-repeat", type=float, default=3.0, help="open jobs per distinct title")
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True, timeout=60)
    rows = report(con, a.min_jobs, a.top, a.min_share, a.min_repeat)
    print(f"{'agency%':>7} {'rep':>5} {'open':>6} {'titles':>6}  board (name)")
    for share, repeat, source, slug, name, n, distinct, hits, quote in rows:
        print(f"{share * 100:6.0f}% {repeat:5.1f} {n:6d} {distinct:6d}  {source}:{slug} ({name})")
        if quote:
            print(f"{'':28s}\"{quote[:200]}\"")


if __name__ == "__main__":
    main()
