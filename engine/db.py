"""SQLite storage: jobs, job_sources (one row per source that lists a job) and companies.

Dedupe: a job seen on two sources keeps ONE row in `jobs` (the first source that reported it) and
one row per source in `job_sources` with that source's url. A job closes only when every source
that listed it has dropped it.

Freshness: first_seen is set once, the first time any source shows the job, and never moves.
hours_since_posted and found_after_hours are computed at query time in the jobs_v view.

Expiry (all timestamps are ISO 'YYYY-MM-DDTHH:MM:SSZ'; cutoffs are computed in Python in that same
format, never compared against sqlite datetime('now'), which uses a space separator):
  - a listing missing from a complete fetch of its board closes at once (close_missing);
  - a job not seen for > STALE_HIDE_HOURS (72 h) is hidden: jobs_v.stale = 1, or use
    `is_open=1 AND last_seen >= visible_cutoff()` (index jobs_last_seen);
  - a job not seen for > STALE_CLOSE_DAYS (14 d) is closed by sweep_stale() at the end of each crawl;
  - a board answering 404/410 twice, >= 20 h apart, is 'gone' and all its jobs close (crawl.py);
  - an excluded board (policy.EXCLUDED_BOARDS, aggregators) never gets crawled; its jobs close.
"""
import argparse
import datetime as _dt
import json
import os
import sqlite3
import sys

from textutil import now_iso

STALE_HIDE_HOURS = 72
STALE_CLOSE_DAYS = 14
ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"
LAST_EXCLUSIONS_CLOSED = 0  # listings closed by apply_exclusions() in the last connect()

DEFAULT_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "jobs.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,               -- source:slug:job_id of the first source that reported it
  source TEXT NOT NULL,
  company_slug TEXT NOT NULL,
  company_name TEXT,
  title TEXT,
  department TEXT,
  employment_type TEXT,
  url TEXT,
  apply_url TEXT,
  posted_at TEXT,
  updated_at TEXT,
  workplace TEXT,                    -- remote|hybrid|onsite|unknown
  location_raw TEXT,
  description_text TEXT,             -- plain text, <= 20k chars; empty for link_only
  salary_min REAL,
  salary_max REAL,
  salary_currency TEXT,
  salary_period TEXT,                -- year|month|hour
  eligibility_scope TEXT,            -- global|countries|regions|unknown
  eligibility_countries TEXT,        -- JSON list ISO-2
  eligibility_regions TEXT,          -- JSON list
  timezones TEXT,
  evidence TEXT,                     -- exact quote(s) from the posting
  needs_review INTEGER,
  distribution TEXT,                 -- full|link_only (policy.SOURCE_POLICY)
  source_label TEXT,
  canonical_url TEXT,
  dedupe_key TEXT,                   -- norm company | norm title | country scope
  first_seen TEXT,
  last_seen TEXT,
  is_open INTEGER DEFAULT 1,
  posted_precision TEXT              -- exact|approx|unknown
);
CREATE INDEX IF NOT EXISTS jobs_board ON jobs(source, company_slug, is_open);
CREATE INDEX IF NOT EXISTS jobs_dedupe ON jobs(dedupe_key);
CREATE INDEX IF NOT EXISTS jobs_scope ON jobs(eligibility_scope, is_open);
CREATE INDEX IF NOT EXISTS jobs_curl ON jobs(canonical_url);

CREATE TABLE IF NOT EXISTS job_sources (
  source_id TEXT PRIMARY KEY,        -- source:slug:job_id as that source reports it
  job_id TEXT NOT NULL,              -- jobs.id it was merged into (itself when it is the primary)
  source TEXT NOT NULL,
  company_slug TEXT NOT NULL,
  url TEXT,
  first_seen TEXT,
  last_seen TEXT,
  is_open INTEGER DEFAULT 1,
  raw_hash TEXT                      -- hash of the raw posting last normalized (crawl skips unchanged ones)
);
CREATE INDEX IF NOT EXISTS job_sources_job ON job_sources(job_id);
CREATE INDEX IF NOT EXISTS job_sources_board ON job_sources(source, company_slug, is_open);

CREATE TABLE IF NOT EXISTS companies (
  ats TEXT NOT NULL,
  slug TEXT NOT NULL,                -- board slug tried on that ATS
  status TEXT NOT NULL,              -- found|not_found|blocked|error
  checked_at TEXT,
  http_status INTEGER,
  yc_slug TEXT,
  name TEXT,
  board_name TEXT,
  website TEXT,
  jobs_count INTEGER,
  last_crawled_at TEXT,
  crawl_status TEXT,
  PRIMARY KEY (ats, slug)
);
CREATE INDEX IF NOT EXISTS companies_yc ON companies(yc_slug);

-- one row per crawl run (owner panel)
CREATE TABLE IF NOT EXISTS crawl_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT,
  finished_at TEXT,
  mode TEXT,                         -- due|recrawl|board|...
  boards_due INTEGER,                -- boards that were due when the run started
  boards_crawled INTEGER,
  boards_failed INTEGER,
  jobs_seen INTEGER,
  jobs_new INTEGER,                  -- listings seen for the first time
  closed_missing INTEGER,            -- listings closed: missing from a complete board fetch
  closed_verified INTEGER,           -- listings closed: detail check of a partial board said 404/410
  closed_gone INTEGER,               -- listings closed: board 404/410 twice >= 20 h apart
  closed_stale INTEGER,              -- listings closed: not seen for > 14 days
  closed_excluded INTEGER,           -- listings closed: board excluded (aggregator)
  boards_gone INTEGER,
  feed_jobs INTEGER,                 -- jobs read from global feeds (Workable XML)
  requests INTEGER,
  duration_s REAL,
  notes TEXT                         -- JSON: per-ATS counts
);

-- job pages of career sites read through their schema.org JobPosting (sources/jsonld_site.py): the
-- posting last read from each page, so a page is fetched again only when new, changed or old
CREATE TABLE IF NOT EXISTS site_pages (
  source TEXT NOT NULL,
  company_slug TEXT NOT NULL,
  url TEXT NOT NULL,
  lastmod TEXT,                      -- sitemap <lastmod> when the page was fetched
  http_status INTEGER,               -- of the last fetch
  raw TEXT,                          -- JSON raw posting (NULL: gone, blocked, or no JobPosting)
  fetched_at TEXT,
  PRIMARY KEY (source, company_slug, url)
);

-- global feeds (one request per run, e.g. Workable XML: at most once per hour)
CREATE TABLE IF NOT EXISTS feeds (
  name TEXT PRIMARY KEY,
  last_run_at TEXT,
  last_status TEXT,
  jobs_seen INTEGER,
  next_due_at TEXT
);
"""

# Columns added to companies after v0 (added by _migrate on old databases).
# tier: hot|warm|quiet (crawl.tier_for); next_due_at: crawl --due picks boards with next_due_at <= now;
# last_new_at: last crawl that found a listing not seen before; gone_first_at: first 404/410 of the
# current streak (NULL after a success); status_reason: why status is excluded/gone.
# kind: NULL = employer, 'recruiter' = publishes openings of other companies (shown as such, never
# excluded for it; aggregators go to policy.EXCLUDED_BOARDS instead). config: per-board JSON for
# sources that need more than a slug (jsonld: listing/sitemap URLs, crawl.py --add-jsonld).
COMPANY_EXTRA = {"tier": "TEXT", "next_due_at": "TEXT", "first_crawled_at": "TEXT", "last_new_at": "TEXT",
                 "last_ok_at": "TEXT", "gone_first_at": "TEXT", "status_reason": "TEXT", "kind": "TEXT",
                 "config": "TEXT"}
COMPANY_KINDS = (None, "recruiter")


# hours_since_posted: now - posted_at. found_after_hours: first_seen - posted_at, only meaningful
# when the job appeared after the board's first crawl (new_since_first_crawl = 1); jobs present on
# the first crawl were already there when we arrived.
VIEW = """
DROP VIEW IF EXISTS jobs_v;
CREATE VIEW jobs_v AS
SELECT j.*,
  CASE WHEN j.posted_at IS NOT NULL THEN ROUND((julianday('now') - julianday(j.posted_at)) * 24, 1) END
    AS hours_since_posted,
  CASE WHEN j.posted_at IS NOT NULL THEN ROUND((julianday(j.first_seen) - julianday(j.posted_at)) * 24, 1) END
    AS found_after_hours,
  CASE WHEN j.first_seen > (SELECT MIN(s.first_seen) FROM job_sources s
                            WHERE s.source = j.source AND s.company_slug = j.company_slug)
       THEN 1 ELSE 0 END AS new_since_first_crawl,
  (SELECT COUNT(*) FROM job_sources s WHERE s.job_id = j.id) AS n_sources,
  CASE WHEN j.last_seen < strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-72 hours') THEN 1 ELSE 0 END AS stale
FROM jobs j;
"""

JOB_COLS = ["id", "source", "company_slug", "company_name", "title", "department", "employment_type",
            "url", "apply_url", "posted_at", "updated_at", "workplace", "location_raw", "description_text",
            "salary_min", "salary_max", "salary_currency", "salary_period", "eligibility_scope",
            "eligibility_countries", "eligibility_regions", "timezones", "evidence", "needs_review",
            "distribution", "source_label", "canonical_url", "dedupe_key", "posted_precision"]


def _migrate(con):
    ccols = {r[1] for r in con.execute("PRAGMA table_info(companies)")}
    added = [c for c in COMPANY_EXTRA if c not in ccols]
    for c in added:
        con.execute(f"ALTER TABLE companies ADD COLUMN {c} {COMPANY_EXTRA[c]}")
    if "first_crawled_at" in added:  # boards crawled before tiers existed: first listing date
        con.execute("UPDATE companies SET first_crawled_at = (SELECT MIN(s.first_seen) FROM job_sources s "
                    "WHERE s.source = companies.ats AND s.company_slug = companies.slug) "
                    "WHERE last_crawled_at IS NOT NULL")
        con.execute("UPDATE companies SET first_crawled_at = last_crawled_at "
                    "WHERE first_crawled_at IS NULL AND last_crawled_at IS NOT NULL")
    con.execute("CREATE INDEX IF NOT EXISTS companies_due ON companies(status, next_due_at)")
    # Single-column last_seen indexes. An (is_open, last_seen) index made the planner pick it for every
    # "... AND is_open=1" lookup (dedupe by canonical_url scanned all open jobs): never add it back.
    con.execute("DROP INDEX IF EXISTS jobs_open_seen")
    con.execute("DROP INDEX IF EXISTS job_sources_open_seen")
    con.execute("CREATE INDEX IF NOT EXISTS jobs_last_seen ON jobs(last_seen)")
    con.execute("CREATE INDEX IF NOT EXISTS job_sources_last_seen ON job_sources(last_seen)")
    if "raw_hash" not in {r[1] for r in con.execute("PRAGMA table_info(job_sources)")}:
        con.execute("ALTER TABLE job_sources ADD COLUMN raw_hash TEXT")
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    if "posted_precision" not in cols:
        con.execute("ALTER TABLE jobs ADD COLUMN posted_precision TEXT")
        con.execute("UPDATE jobs SET posted_precision = CASE WHEN posted_at IS NULL THEN 'unknown' "
                    "ELSE 'exact' END")  # the four original ATS all send timestamps
    # every job needs its own job_sources row (databases created before job_sources existed)
    con.execute("INSERT OR IGNORE INTO job_sources (source_id, job_id, source, company_slug, url, first_seen, "
                "last_seen, is_open) SELECT id, id, source, company_slug, url, first_seen, last_seen, is_open "
                "FROM jobs WHERE id NOT IN (SELECT source_id FROM job_sources)")
    con.commit()
    global LAST_EXCLUSIONS_CLOSED
    LAST_EXCLUSIONS_CLOSED = apply_exclusions(con)
    if "next_due_at" in added:
        import crawl  # tier rules live with the scheduler
        crawl.init_schedule(con)


def connect(path=DEFAULT_DB, migrate=True):
    """migrate=False: pragmas only (crawl worker threads; the main thread already migrated)."""
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    con = sqlite3.connect(path, timeout=60)  # several crawl processes may share one file
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA cache_size=-8000")  # ~8 MB page cache, low RAM
    con.execute("PRAGMA busy_timeout=60000")
    if migrate:
        con.executescript(SCHEMA)
        _migrate(con)
        con.executescript(VIEW)
    return con


def _row(j):
    row = []
    for c in JOB_COLS:
        v = j.get(c)
        if c in ("eligibility_countries", "eligibility_regions"):
            v = json.dumps(v or [])
        elif c == "needs_review":
            v = 1 if v else 0
        row.append(v)
    return row


def find_duplicate(con, j):
    """jobs.id of an open job from ANOTHER source with the same canonical url or dedupe key.
    Same-source matches are not merged: one board can list two openings with the same title."""
    cu = j.get("canonical_url")
    if cu:
        r = con.execute("SELECT id FROM jobs INDEXED BY jobs_curl WHERE canonical_url=? AND source!=? AND is_open=1 LIMIT 1",
                        (cu, j["source"])).fetchone()
        if r:
            return r[0]
    dk = j.get("dedupe_key")
    if dk and not dk.startswith("|"):
        r = con.execute("SELECT id FROM jobs INDEXED BY jobs_dedupe WHERE dedupe_key=? AND source!=? AND is_open=1 LIMIT 1",
                        (dk, j["source"])).fetchone()
        if r:
            return r[0]
    return None


# Fields that come from a posting's detail page/description. A listing-only refresh (detail budget
# spent, so description_text is empty) must not wipe what an earlier detail fetch stored.
DETAIL_COLS = {"description_text", "salary_min", "salary_max", "salary_currency", "salary_period",
               "eligibility_scope", "eligibility_countries", "eligibility_regions", "timezones", "evidence",
               "needs_review", "dedupe_key", "posted_at", "posted_precision", "employment_type", "location_raw"}


def _update_expr(c):
    if c in DETAIL_COLS:
        return (f"{c}=CASE WHEN COALESCE(excluded.description_text,'')='' AND COALESCE(jobs.description_text,'')!='' "
                f"THEN jobs.{c} ELSE excluded.{c} END")
    return f"{c}=excluded.{c}"


def upsert_jobs(con, jobs, seen_at=None, stats=None):
    """Insert or update jobs (iterable). first_seen is never moved, last_seen refreshed, reopens.
    A job already known from another source is merged: only a job_sources row is added.
    stats (dict, optional): 'new' counts listings seen for the first time."""
    seen_at = seen_at or now_iso()
    n = 0
    sql_cols = JOB_COLS + ["first_seen", "last_seen", "is_open"]
    placeholders = ",".join("?" for _ in sql_cols)
    # description_text last, so the CASE of the other detail columns reads the OLD description
    cols = [c for c in JOB_COLS if c not in ("id", "description_text")] + ["description_text"]
    updates = ",".join(_update_expr(c) for c in cols)
    sql = (f"INSERT INTO jobs ({','.join(sql_cols)}) VALUES ({placeholders}) "
           f"ON CONFLICT(id) DO UPDATE SET {updates}, last_seen=excluded.last_seen, is_open=1")
    for j in jobs:
        sid = j["id"]
        r = con.execute("SELECT job_id FROM job_sources WHERE source_id=?", (sid,)).fetchone()
        if r:
            canon = r[0]
            con.execute("UPDATE job_sources SET last_seen=?, is_open=1, url=?, raw_hash=? WHERE source_id=?",
                        (seen_at, j.get("url"), j.get("_raw_hash"), sid))
        else:
            canon = find_duplicate(con, j) or sid
            con.execute("INSERT INTO job_sources (source_id, job_id, source, company_slug, url, first_seen, "
                        "last_seen, is_open, raw_hash) VALUES (?,?,?,?,?,?,?,1,?)",
                        (sid, canon, j["source"], j["company_slug"], j.get("url"), seen_at, seen_at, j.get("_raw_hash")))
            if stats is not None:
                stats["new"] = stats.get("new", 0) + 1
        if canon == sid:
            con.execute(sql, _row(j) + [seen_at, seen_at, 1])
        else:
            con.execute("UPDATE jobs SET last_seen=?, is_open=1 WHERE id=?", (seen_at, canon))
        n += 1
    return n


def touch_listings(con, source_ids, seen_at):
    """Listings seen again with an unchanged raw posting: refresh last_seen (and reopen) without
    re-normalizing. The job row they belong to is refreshed too."""
    rows = [(seen_at, sid) for sid in source_ids]
    con.executemany("UPDATE job_sources SET last_seen=?, is_open=1 WHERE source_id=?", rows)
    con.executemany("UPDATE jobs SET last_seen=?, is_open=1 WHERE id=(SELECT job_id FROM job_sources "
                    "WHERE source_id=?)", rows)
    return len(rows)


def close_missing(con, source, slug, seen_at):
    """After a successful, complete fetch of a board: mark its listings not seen now as closed.
    A job closes only when no source lists it any more. Returns listings closed."""
    cur = con.execute("UPDATE job_sources SET is_open=0 WHERE source=? AND company_slug=? AND is_open=1 "
                      "AND last_seen < ?", (source, slug, seen_at))
    n = cur.rowcount
    if n:
        con.execute("UPDATE jobs SET is_open=0 WHERE is_open=1 AND id IN (SELECT job_id FROM job_sources "
                    "WHERE source=? AND company_slug=? AND last_seen < ?) AND NOT EXISTS "
                    "(SELECT 1 FROM job_sources s WHERE s.job_id = jobs.id AND s.is_open=1)",
                    (source, slug, seen_at))
    return n


def save_company(con, ats, slug, status, http_status=None, yc_slug=None, name=None, board_name=None,
                 website=None):
    con.execute(
        "INSERT INTO companies (ats, slug, status, checked_at, http_status, yc_slug, name, board_name, website) "
        "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(ats, slug) DO UPDATE SET "
        "status=CASE WHEN companies.status='excluded' THEN 'excluded' ELSE excluded.status END, "
        "checked_at=excluded.checked_at, http_status=excluded.http_status, "
        "yc_slug=COALESCE(excluded.yc_slug, yc_slug), name=COALESCE(excluded.name, name), "
        "board_name=COALESCE(excluded.board_name, board_name), website=COALESCE(excluded.website, website)",
        (ats, slug, status, now_iso(), http_status, yc_slug, name, board_name, website))


# ---------------- expiry ----------------

def iso_ago(hours=0.0, now=None):
    """ISO 'YYYY-MM-DDTHH:MM:SSZ' of now - hours (now: datetime or ISO string; default utcnow)."""
    return iso_shift(-hours, now)


def iso_shift(hours, now=None):
    if now is None:
        now = _dt.datetime.now(_dt.timezone.utc)
    elif isinstance(now, str):
        now = parse_iso(now)
    return (now + _dt.timedelta(hours=hours)).strftime(ISO_FMT)


def parse_iso(s):
    return _dt.datetime.strptime(s, ISO_FMT).replace(tzinfo=_dt.timezone.utc)


def hours_between(a, b):
    """b - a in hours, both ISO strings."""
    return (parse_iso(b) - parse_iso(a)).total_seconds() / 3600.0


def visible_cutoff(now=None):
    """Jobs with last_seen older than this are hidden from the web:
    WHERE is_open=1 AND last_seen >= :cutoff   (index jobs_last_seen)."""
    return iso_ago(STALE_HIDE_HOURS, now)


def close_listings_where(con, where, params):
    """Close job_sources rows matching `where` (open ones only), then every job that has no open
    listing left. Returns (listings closed, jobs closed)."""
    ids = [r[0] for r in con.execute(f"SELECT DISTINCT job_id FROM job_sources WHERE is_open=1 AND ({where})", params)]
    n = con.execute(f"UPDATE job_sources SET is_open=0 WHERE is_open=1 AND ({where})", params).rowcount
    nj = 0
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ",".join("?" for _ in chunk)
        nj += con.execute(f"UPDATE jobs SET is_open=0 WHERE is_open=1 AND id IN ({marks}) AND NOT EXISTS "
                          f"(SELECT 1 FROM job_sources s WHERE s.job_id = jobs.id AND s.is_open=1)", chunk).rowcount
    return n, nj


def close_board(con, source, slug):
    """Close every open listing of one board (board gone or excluded)."""
    return close_listings_where(con, "source=? AND company_slug=?", (source, slug))


def sweep_stale(con, now=None, days=STALE_CLOSE_DAYS):
    """Close listings and jobs not seen for more than `days`. Returns (listings, jobs) closed."""
    cutoff = iso_ago(days * 24, now)
    with con:
        n, nj = close_listings_where(con, "last_seen < ?", (cutoff,))
        # a job row whose own last_seen is that old (merged rows keep it fresh from any source)
        nj += con.execute("UPDATE jobs SET is_open=0 WHERE is_open=1 AND last_seen < ?", (cutoff,)).rowcount
    return n, nj


def set_board_kind(con, ats, slug, kind):
    """Mark a board as a recruiter (kind='recruiter') or back to an employer (None)."""
    if kind not in COMPANY_KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    return con.execute("UPDATE companies SET kind=? WHERE ats=? AND slug=?", (kind, ats, slug)).rowcount


def exclude_board(con, ats, slug, reason):
    """Mark a board as not an employer (aggregator/reposter): never crawled, its jobs closed."""
    with con:
        con.execute("INSERT INTO companies (ats, slug, status, checked_at) VALUES (?,?,'excluded',?) "
                    "ON CONFLICT(ats, slug) DO NOTHING", (ats, slug, now_iso()))
        con.execute("UPDATE companies SET status='excluded', status_reason=?, next_due_at=NULL "
                    "WHERE ats=? AND slug=?", (reason, ats, slug))
        return close_board(con, ats, slug)


def apply_exclusions(con):
    """Apply policy.EXCLUDED_BOARDS. Cheap when already applied. Returns listings closed."""
    from policy import EXCLUDED_BOARDS
    n = 0
    for (ats, slug), reason in EXCLUDED_BOARDS.items():
        r = con.execute("SELECT status FROM companies WHERE ats=? AND slug=?", (ats, slug)).fetchone()
        open_left = con.execute("SELECT 1 FROM job_sources WHERE source=? AND company_slug=? AND is_open=1 LIMIT 1",
                                (ats, slug)).fetchone()
        if (r and r[0] == "excluded") and not open_left:
            continue
        n += exclude_board(con, ats, slug, reason)[0]
    return n


# ---------------- one-off maintenance ----------------

SLIM_DESC_CAP = 4000


def slim(src, out, cap=SLIM_DESC_CAP, log=print):
    """Copy `src` into a NEW file `out` (src is never written), truncate description_text to `cap`
    characters there and VACUUM it. Returns (bytes before, bytes after)."""
    if os.path.exists(out):
        raise SystemExit(f"{out} exists; remove it first")
    before = os.path.getsize(src) + (os.path.getsize(src + "-wal") if os.path.exists(src + "-wal") else 0)
    s = sqlite3.connect(f"file:{os.path.abspath(src)}?mode=ro", uri=True, timeout=60)
    s.execute("VACUUM INTO ?", (out,))  # consistent snapshot, the original stays untouched
    s.close()
    con = sqlite3.connect(out)
    con.execute("PRAGMA journal_mode=DELETE")
    n = con.execute("UPDATE jobs SET description_text = substr(description_text, 1, ?) "
                    "WHERE length(description_text) > ?", (cap, cap)).rowcount
    con.commit()
    log(f"truncated {n} descriptions to {cap} chars")
    con.execute("VACUUM")
    con.execute("PRAGMA journal_mode=WAL")
    con.close()
    after = os.path.getsize(out)
    log(f"{src}: {before / 1e6:.1f} MB (with WAL) -> {out}: {after / 1e6:.1f} MB")
    return before, after


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="db maintenance")
    ap.add_argument("cmd", choices=["slim"])
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--out", default=None, help="default: <db dir>/jobs.slim.db")
    ap.add_argument("--cap", type=int, default=SLIM_DESC_CAP)
    a = ap.parse_args()
    if a.cmd == "slim":
        out = a.out or os.path.join(os.path.dirname(os.path.abspath(a.db)), "jobs.slim.db")
        slim(a.db, out, a.cap)


if __name__ == "__main__":
    main()
