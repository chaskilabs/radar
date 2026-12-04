"""Crawl CLI: discover companies, fetch their boards, upsert jobs, close missing jobs.

Examples:
  python crawl.py --due --max-minutes 12              # scheduled run: due boards, most overdue first
  python crawl.py --discover 150                      # probe 150 new YC companies (Ashby/Greenhouse/Lever)
  python crawl.py --discover 120 --ats personio,teamtailor,recruitee --europe-first
  python crawl.py --workday-seeds 30                  # Workday career sites from companies.WORKDAY_SEEDS
  python crawl.py --jazzhr 60 --jazzhr-feed 3         # companies from JazzHR's public sitemap
  python crawl.py --join 80                           # companies from join.com/companies/sitemap.xml
  python crawl.py --dover-census                      # count Dover companies/jobs (no jobs stored)
  python crawl.py --recrawl [--only ats1,ats2]        # re-fetch every known board (one thread)
  python crawl.py --board ashby:openrouter --board workday:nvidia.wd5/NVIDIAExternalCareerSite
  python crawl.py --board oracle_ce:epvw.fa.us6.oraclecloud.com/CX_1 --name Interbank
                                                      # Oracle HCM Candidate Experience site; --name is stored
  python crawl.py --feed workable                     # Workable global XML feed now (never twice per hour)
  python crawl.py --exclude lever:somereposter --reason "aggregator: ..."
  python crawl.py --add-jsonld https://niuro.io/jobs/ --jobs-sitemap https://niuro.io/sitemap-jobs.xml --recruiter
                                                      # a career site with schema.org JobPosting: store, crawl once

Scheduling (--due): one worker thread per ATS (each its own net.Client and sqlite connection, short
write transactions), so each ATS host still gets at most 1 request per second (Workable 4 s), robots
checked. A board's tier sets how often it is fetched (tier_for):
  hot   every 1 h : a new listing in the last 7 days, or more than 100 open listings
  quiet every 24 h: tracked for 30+ days and no new listing in 30 days
  warm  every 6 h : everything else (and every board with no history yet)
companies.next_due_at stores the next time; each run takes due boards, most overdue first, and stops
starting boards after --max-minutes.

Expiry (rules with exact thresholds in db.py and README.md):
  complete fetch: listings missing from it close at once.
  partial fetch (Workday past 2000, a page that failed): nothing closes from the listing; up to
    --verify unseen listings are checked one by one (sources that have check_job: Workday);
    a 404/410 closes that listing, an open one is refreshed. The 14-day rule covers the rest.
  404/410 for the board twice, the second at least 20 h after the first: every job closes and the
    board becomes status 'gone'. 429, 5xx, network errors and robots blocks never count.
  end of every run: listings and jobs not seen for 14 days close (db.sweep_stale).

Post-crawl passes (after all boards, same connection, time-boxed by --post-minutes, skipped with --no-post):
  quality.run (language, scam, ghost labels) then skills_pass.run (skills, titles, seniority, years). Both are
  incremental; a pass cut by the time box resumes on the next run. A failing pass is logged, never fatal.
"""
import argparse
import hashlib
import json
import sqlite3
import sys
import threading
import time
import zlib

import db as dbm
import quality
import skills_pass
import area_pass
from companies import discover, DEFAULT_ATS, WORKDAY_SEEDS
from net import Client, FetchError
from policy import policy_for
from sources import REGISTRY, jazzhr, join, dover, workable_feed, jsonld_site, oracle_ce
from textutil import now_iso

HOT_NEW_DAYS = 7
HOT_OPEN_JOBS = 100
QUIET_DAYS = 30
TIER_HOURS = {"hot": 1.0, "warm": 6.0, "quiet": 24.0}
GONE_STATUSES = (404, 410)
GONE_GAP_HOURS = 20.0
VERIFY_PER_BOARD = 25
SINGLE_HOST_ATS = {"ashby", "greenhouse", "lever", "workable", "join", "solides"}  # one API host for all boards
NOT_CRAWLED_ATS = {"dover", "none"}
STAT_KEYS = ("boards", "failed", "jobs", "new", "closed_missing", "closed_verified", "closed_gone",
             "boards_gone", "closed_stale", "closed_excluded", "feed_jobs", "requests")


WRITE_CHUNK = 200  # jobs per write transaction: the sqlite write lock is held only briefly
BUSY_RETRIES = 3


def raw_hash(raw, company_name=None):
    """Fingerprint of one raw posting (plus the name we pass to normalize). Same hash as last time:
    the posting did not change, so it is only touched, not normalized and classified again."""
    try:
        blob = json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return None
    return hashlib.blake2b(f"{company_name}|{blob}".encode("utf-8", "replace"), digest_size=12).hexdigest()


def _write(con, fn, *args):
    """Run fn(con, *args) in its own short transaction; retry when another writer holds the lock."""
    for attempt in range(BUSY_RETRIES):
        try:
            with con:
                return fn(con, *args)
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or attempt == BUSY_RETRIES - 1:
                raise
            time.sleep(2.0 * (attempt + 1))


def new_stats():
    return {k: 0 for k in STAT_KEYS}


def tier_for(open_jobs, last_new_at, first_crawled_at, now=None):
    """(tier, hours until next fetch) from a board's history. ISO strings compare as times."""
    now = now or now_iso()
    if (last_new_at and last_new_at >= dbm.iso_ago(HOT_NEW_DAYS * 24, now)) or (open_jobs or 0) > HOT_OPEN_JOBS:
        return "hot", TIER_HOURS["hot"]
    month_ago = dbm.iso_ago(QUIET_DAYS * 24, now)
    if first_crawled_at and first_crawled_at <= month_ago and not (last_new_at and last_new_at >= month_ago):
        return "quiet", TIER_HOURS["quiet"]
    return "warm", TIER_HOURS["warm"]


def init_schedule(con, now=None):
    """Give every found board a tier and next_due_at (last crawl + tier interval). Run once by the
    db migration that adds the columns; safe to run again."""
    now = now or now_iso()
    rows = con.execute("SELECT ats, slug, jobs_count, last_new_at, first_crawled_at, last_crawled_at "
                       "FROM companies WHERE status='found'").fetchall()
    upd = []
    for ats, slug, n, last_new, first, last in rows:
        tier, h = tier_for(n, last_new, first, now)
        upd.append((tier, dbm.iso_shift(h, last) if last else None, ats, slug))
    with con:
        con.executemany("UPDATE companies SET tier=?, next_due_at=? WHERE ats=? AND slug=?", upd)
    return len(upd)


def _retry_hours(status):
    if status == -3:
        return 24.0  # robots disallows: check again tomorrow
    if status in (429, 500, 502, 503, 504, -1, -2):
        return 1.0
    return 6.0


def record_failure(con, ats, slug, status, now, gone_first_at, stats, log=print):
    """Board fetch failed with HTTP `status`. Only 404/410 count toward 'gone', and only when the
    second one comes >= GONE_GAP_HOURS after the first of the streak; anything else is inconclusive
    and leaves the streak as it is. Returns True when the board was declared gone."""
    word = f"error {status}" if status != -3 else "blocked by robots"
    if status in GONE_STATUSES:
        if gone_first_at and dbm.hours_between(gone_first_at, now) >= GONE_GAP_HOURS:
            with con:
                n, _ = dbm.close_board(con, ats, slug)
                con.execute("UPDATE companies SET status='gone', status_reason=?, crawl_status=?, last_crawled_at=?, "
                            "next_due_at=NULL WHERE ats=? AND slug=?",
                            (f"HTTP {status} at {gone_first_at} and {now}", word, now, ats, slug))
            stats["closed_gone"] += n
            stats["boards_gone"] += 1
            log(f"   {ats}:{slug} gone (HTTP {status} twice, {gone_first_at} and {now}): {n} listings closed")
            return True
        first = gone_first_at or now
        with con:
            con.execute("UPDATE companies SET gone_first_at=?, next_due_at=?, crawl_status=?, last_crawled_at=? "
                        "WHERE ats=? AND slug=?",
                        (first, dbm.iso_shift(GONE_GAP_HOURS, first), word, now, ats, slug))
        return False
    with con:
        con.execute("UPDATE companies SET crawl_status=?, last_crawled_at=?, next_due_at=? WHERE ats=? AND slug=?",
                    (word, now, dbm.iso_shift(_retry_hours(status), now), ats, slug))
    return False


def verify_unseen(con, client, mod, ats, slug, seen_at, limit, log=print):
    """Partial board: check up to `limit` open listings missing from this fetch (oldest first).
    Returns (closed, refreshed)."""
    rows = con.execute("SELECT source_id, url FROM job_sources WHERE source=? AND company_slug=? AND is_open=1 "
                       "AND last_seen < ? ORDER BY last_seen LIMIT ?", (ats, slug, seen_at, limit)).fetchall()
    alive, dead = [], []
    for sid, url in rows:
        try:
            ok = mod.check_job(url, slug, client)
        except Exception:  # a surprise on one listing must not stop the board
            ok = None
        if ok is True:
            alive.append(sid)
        elif ok is False:
            dead.append(sid)
    closed = 0
    with con:
        for i in range(0, len(alive), 500):
            ch = alive[i:i + 500]
            marks = ",".join("?" for _ in ch)
            con.execute(f"UPDATE job_sources SET last_seen=?, is_open=1 WHERE source_id IN ({marks})", [seen_at] + ch)
            con.execute(f"UPDATE jobs SET last_seen=? WHERE id IN (SELECT job_id FROM job_sources WHERE source_id IN "
                        f"({marks}))", [seen_at] + ch)
        for i in range(0, len(dead), 500):
            ch = dead[i:i + 500]
            closed += dbm.close_listings_where(con, f"source_id IN ({','.join('?' for _ in ch)})", ch)[0]
    if rows:
        log(f"   {ats}:{slug}: verified {len(rows)} unseen listings: {len(alive)} open, {closed} closed")
    return closed, len(alive)


def crawl_board(con, client, ats, slug, company_name=None, details=None, log=print, raws=None, stats=None,
                verify=VERIFY_PER_BOARD):
    """details: {ats: max detail requests per board}. Returns jobs seen, or None on failure/skip.
    raws: postings already fetched (discover.py uses the fetch itself as the probe).
    stats: dict from new_stats(), updated in place."""
    st = stats if stats is not None else new_stats()
    mod = REGISTRY[ats]
    seen_at = now_iso()
    row = con.execute("SELECT status, first_crawled_at, last_new_at, gone_first_at FROM companies "
                      "WHERE ats=? AND slug=?", (ats, slug)).fetchone()
    if row and row[0] == "excluded":
        log(f"   {ats}:{slug} skipped: excluded")
        return None
    first_crawled_at, last_new_at, gone_first_at = row[1:] if row else (None, None, None)
    kw = {}
    if details and ats in details:
        kw["details"] = details[ats]
    if getattr(mod, "USES_DB", False):
        kw["con"] = con  # board config and page cache live in the db (jsonld)
    try:
        if raws is None:
            raws = mod.fetch(slug, client, **kw)
    except FetchError as e:
        record_failure(con, ats, slug, e.status, seen_at, gone_first_at, st, log)
        log(f"   {ats}:{slug} fetch failed: {e}")
        return None
    except Exception as e:  # a parser surprise on one board must not stop the crawl
        with con:
            con.execute("UPDATE companies SET last_crawled_at=?, crawl_status=?, next_due_at=? WHERE ats=? AND slug=?",
                        (seen_at, f"error {type(e).__name__}", dbm.iso_shift(TIER_HOURS["warm"], seen_at), ats, slug))
        log(f"   {ats}:{slug} failed: {type(e).__name__}: {e}")
        return None
    complete = getattr(raws, "complete", True)
    note = getattr(raws, "note", "")
    n_bad = 0

    # Normalize (classification is CPU-heavy) BEFORE opening a write transaction, so the sqlite write
    # lock is held only for the inserts. A raw posting identical to last time is only touched.
    # Memory stays at one board's normalized jobs.
    known = dict(con.execute("SELECT raw_hash, source_id FROM job_sources WHERE source=? AND company_slug=? "
                             "AND raw_hash IS NOT NULL", (ats, slug)).fetchall())
    jobs, touched = [], []
    while raws:
        raw = raws.pop()  # drop each raw posting once normalized
        h = raw_hash(raw, company_name)
        if h and h in known:
            touched.append(known.pop(h))
            continue
        try:
            j = mod.normalize(raw, slug, company_name)
            j["_raw_hash"] = h
            jobs.append(j)
        except Exception as ex:  # one bad posting must not stop the board
            n_bad += 1
            log(f"   normalize error {ats}:{slug}: {type(ex).__name__}: {ex}")
    del known
    n_ok = len(jobs) + len(touched)

    b = {}
    for i in range(0, len(touched), 1000):
        _write(con, dbm.touch_listings, touched[i:i + 1000], seen_at)
    for i in range(0, len(jobs), WRITE_CHUNK):
        _write(con, dbm.upsert_jobs, jobs[i:i + WRITE_CHUNK], seen_at, b)
    del jobs, touched
    closed = _write(con, dbm.close_missing, ats, slug, seen_at) if complete else 0
    closed_v = 0
    if not complete and verify and hasattr(mod, "check_job"):
        closed_v, _ = verify_unseen(con, client, mod, ats, slug, seen_at, verify, log)
    new = b.get("new", 0)
    if new and first_crawled_at:  # on a board's first crawl every listing is "new": not a signal
        last_new_at = seen_at
    tier, hours = tier_for(n_ok, last_new_at, first_crawled_at or seen_at, seen_at)
    with con:
        con.execute("UPDATE companies SET last_crawled_at=?, crawl_status=?, jobs_count=?, "
                    "first_crawled_at=COALESCE(first_crawled_at, ?), last_new_at=?, last_ok_at=?, gone_first_at=NULL, "
                    "tier=?, next_due_at=?, status=CASE WHEN status='gone' THEN 'found' ELSE status END, "
                    "status_reason=CASE WHEN status='gone' THEN NULL ELSE status_reason END WHERE ats=? AND slug=?",
                    (seen_at, "ok" if complete else "partial", n_ok, seen_at, last_new_at, seen_at, tier,
                     dbm.iso_shift(hours, seen_at), ats, slug))
    st["jobs"] += n_ok
    st["new"] += new
    st["closed_missing"] += closed
    st["closed_verified"] += closed_v
    log(f"   {ats}:{slug}: {n_ok} jobs, {new} new, {closed + closed_v} closed"
        + ("" if complete else " (partial: only verified listings closed)")
        + (f", {n_bad} bad" if n_bad else "") + f", tier {tier}" + (f" [{note}]" if note else ""))
    return n_ok


def ensure_company(con, ats, slug, name=None, status="found"):
    if not con.execute("SELECT 1 FROM companies WHERE ats=? AND slug=?", (ats, slug)).fetchone():
        dbm.save_company(con, ats, slug, status, None, None, name)
        con.commit()


def add_jsonld_site(con, client, url, sitemap=None, pattern=None, name=None, recruiter=False,
                    max_pages=jsonld_site.MAX_PAGES, log=print):
    """Store a career site as board jsonld:<host> with its config (and kind 'recruiter' when asked).
    One GET of the listing page reads the site name when none is given. Returns the slug.
    Raises ValueError (bad URL) or jsonld_site.BlockedHost."""
    slug, cfg = jsonld_site.make_config(url, sitemap, pattern, max_pages)
    status, site_name = jsonld_site.probe(url, client)
    if status != 200:
        log(f"jsonld {slug}: listing answered {status}" + (" (blocked by robots.txt)" if status == -3 else ""))
    with con:
        dbm.save_company(con, "jsonld", slug, "found" if status == 200 else "error", status, None,
                         name or None, site_name, f"https://{slug}/")
        con.execute("UPDATE companies SET config=? WHERE ats='jsonld' AND slug=?", (json.dumps(cfg, sort_keys=True), slug))
        dbm.set_board_kind(con, "jsonld", slug, "recruiter" if recruiter else None)
    log(f"jsonld {slug}: stored ({name or site_name or 'no name'}, "
        f"{'recruiter' if recruiter else 'employer'}): {json.dumps(cfg, sort_keys=True)}")
    return slug if status == 200 else None


def probe_and_save(con, client, ats, slug):
    status, board_name = REGISTRY[ats].probe(slug, client)
    st = "found" if status == 200 else "not_found" if status in (404, 410, 422) else \
        "blocked" if status == -3 else "error"
    dbm.save_company(con, ats, slug, st, status, None, None, board_name)
    con.commit()
    return st


def dover_census(con, client, log=print):
    """Counts only. Robots disallows /api/, where Dover serves the job data."""
    counts = dover.census(client)
    with con:
        for slug, n in counts.items():
            dbm.save_company(con, "dover", slug, "census", 200)
            con.execute("UPDATE companies SET jobs_count=?, crawl_status=? WHERE ats='dover' AND slug=?",
                        (n, "skipped: " + dover.SKIP_REASON, slug))
    log(f"dover census: {len(counts)} companies, {sum(counts.values())} job urls (not fetched: {dover.SKIP_REASON})")
    return counts


# ---------------- Workable global feed ----------------

FEED_BATCH = 500
FEED_MIN_SHRINK = 0.5  # a complete feed with fewer than half the jobs of the last one closes nothing


def run_workable_feed(con, client, log=print, force=False, now=None):
    """Stream the Workable XML feed and upsert every job of companies we do not crawl as a board.
    Jobs of boards crawled directly (status found/excluded/gone) are left to their board crawl.
    Never more than one request per hour (Workable's rule), even with force. Returns stats."""
    st = new_stats()
    now = now or now_iso()
    row = con.execute("SELECT last_run_at, next_due_at, jobs_seen FROM feeds WHERE name='workable'").fetchone()
    last_run, next_due, prev = row if row else (None, None, None)
    if last_run and dbm.hours_between(last_run, now) < 1.0:
        log(f"workable feed: last request {last_run}, at most one per hour: skipped")
        return st
    if next_due and next_due > now and not force:
        return st
    with con:  # record the attempt first: a failed request still counts toward the hourly limit
        con.execute("INSERT INTO feeds (name, last_run_at, last_status, jobs_seen, next_due_at) VALUES "
                    "('workable', ?, 'running', ?, ?) ON CONFLICT(name) DO UPDATE SET last_run_at=excluded.last_run_at, "
                    "last_status='running', next_due_at=excluded.next_due_at", (now, prev, dbm.iso_shift(1.0, now)))
    status_of = {}
    for slug, status in con.execute("SELECT slug, status FROM companies WHERE ats='workable'"):
        status_of[slug] = status
    board_codes = {sid.rsplit(":", 1)[1].upper() for (sid,) in con.execute(
        "SELECT s.source_id FROM job_sources s JOIN companies c ON c.ats='workable' AND c.slug=s.company_slug "
        "WHERE s.source='workable' AND c.status IN ('found','excluded','gone')")}
    try:
        resp, stream, downloaded = workable_feed.open_feed(client)
    except FetchError as e:
        with con:
            con.execute("UPDATE feeds SET last_status=? WHERE name='workable'", (f"error {e.status}",))
        log(f"workable feed: {e}")
        return st
    reader = workable_feed.FeedReader(stream)
    batch, touched, counts, ensured, bad, skipped = [], [], {}, set(), 0, 0
    b = {}
    # unchanged postings since the last feed run are only touched (no normalize/classify)
    known = dict(con.execute("SELECT raw_hash, source_id FROM job_sources WHERE source='workable' "
                             "AND raw_hash IS NOT NULL").fetchall())

    def flush():
        if touched:
            _write(con, dbm.touch_listings, list(touched), now)
            touched.clear()
        with con:
            for job in batch:
                sl = job["company_slug"]
                if sl not in ensured:
                    con.execute("INSERT INTO companies (ats, slug, status, checked_at, http_status, name, website) "
                                "VALUES ('workable', ?, 'feed', ?, 200, ?, ?) ON CONFLICT(ats, slug) DO NOTHING",
                                (sl, now, job.get("company_name"), job.pop("_website", None)))
                    ensured.add(sl)
                job.pop("_website", None)
            dbm.upsert_jobs(con, batch, now, b)
        batch.clear()

    try:
        for rec in reader:
            code = workable_feed.shortcode(rec)
            if not code or code in board_codes:
                skipped += 1
                continue
            slug = workable_feed.slug_for(rec)
            if not slug:
                bad += 1
                continue
            if status_of.get(slug) in ("found", "gone"):
                slug += "-wf"  # same name as a board crawled directly: keep the two apart
            if status_of.get(slug) == "excluded":
                skipped += 1
                continue
            h = raw_hash(rec, slug)
            if h in known:
                touched.append(known.pop(h))
                counts[slug] = counts.get(slug, 0) + 1
                if len(touched) >= 1000:
                    flush()
                continue
            try:
                job = workable_feed.normalize(rec, slug)
            except Exception:  # one bad posting must not stop the feed
                bad += 1
                continue
            job["_website"] = rec.get("website") or None
            job["_raw_hash"] = h
            batch.append(job)
            counts[slug] = counts.get(slug, 0) + 1
            if len(batch) >= FEED_BATCH:
                flush()
                if reader.count % 20000 < FEED_BATCH:
                    log(f"workable feed: {reader.count} read, {sum(counts.values())} stored")
        flush()
    except Exception as e:  # cut stream, bad gzip, bad XML: keep what was stored, close nothing
        log(f"workable feed: stream stopped: {type(e).__name__}: {e}")
        try:
            flush()
        except Exception as e2:
            batch.clear()
            log(f"workable feed: last batch not stored: {type(e2).__name__}: {e2}")
    finally:
        resp.close()
    total = sum(counts.values())
    closed = 0
    ok = downloaded and reader.complete and (not prev or total >= prev * FEED_MIN_SHRINK)
    with con:
        if ok:
            closed = dbm.close_listings_where(
                con, "source='workable' AND last_seen < ? AND company_slug IN "
                     "(SELECT slug FROM companies WHERE ats='workable' AND status='feed')", (now,))[0]
            con.execute("UPDATE companies SET jobs_count=0, last_crawled_at=?, crawl_status='feed' "
                        "WHERE ats='workable' AND status='feed'", (now,))
        con.executemany("UPDATE companies SET jobs_count=?, last_crawled_at=?, crawl_status='feed', last_ok_at=? "
                        "WHERE ats='workable' AND slug=?", [(n, now, now, sl) for sl, n in counts.items()])
        con.execute("UPDATE feeds SET last_status=?, jobs_seen=? WHERE name='workable'",
                    ("ok" if ok else "partial", total if ok else prev))
    st["feed_jobs"] = total
    st["jobs"] = total
    st["new"] = b.get("new", 0)
    st["closed_missing"] = closed
    st["requests"] = 1
    log(f"workable feed: {reader.count} jobs read, {total} stored ({len(counts)} companies), {st['new']} new, "
        f"{closed} closed, {skipped} skipped (crawled boards/excluded), {bad} bad, "
        f"{'complete' if reader.complete else 'INCOMPLETE: nothing closed'}")
    return st


# ---------------- scheduled run ----------------

def host_key(ats, slug):
    """Key of the host a board lives on: same key = same host = same worker."""
    if ats in SINGLE_HOST_ATS:
        return ats
    return ats + ":" + slug.split("/", 1)[0].lower()


def due_boards(con, now=None, only=None, force=0):
    """[(ats, slug, name)] of found boards whose next_due_at has passed, most overdue first
    (never-scheduled boards first). force=N: the N boards closest to due, due or not."""
    now = now or now_iso()
    cond = "" if force else "AND (next_due_at IS NULL OR next_due_at <= ?) "
    rows = con.execute("SELECT ats, slug, COALESCE(name, board_name) FROM companies WHERE status='found' " + cond +
                       "ORDER BY next_due_at IS NOT NULL, next_due_at, last_crawled_at", () if force else (now,)).fetchall()
    rows = [r for r in rows if r[0] in REGISTRY and r[0] not in NOT_CRAWLED_ATS and (not only or r[0] in only)]
    return rows[:force] if force else rows


def _merge(agg, st, key, lock):
    with lock:
        for k in STAT_KEYS:
            agg[k] += st.get(k, 0)
        per = agg.setdefault("per", {}).setdefault(key, new_stats())
        for k in STAT_KEYS:
            per[k] += st.get(k, 0)


def due_worker(db_path, key, ats, boards, details, deadline, agg, lock, log, verify=VERIFY_PER_BOARD,
               respect_robots=True):
    con = dbm.connect(db_path, migrate=False)
    client = Client(min_interval=policy_for(ats).get("min_interval_s", 1.0), respect_robots=respect_robots)
    st = new_stats()
    plog = lambda m: log(f"[{key}] {m.strip()}")
    for slug, name in boards:
        if deadline and time.time() > deadline:
            break
        try:
            n = crawl_board(con, client, ats, slug, name, details, log=plog, stats=st, verify=verify)
        except sqlite3.OperationalError as e:  # locked longer than busy_timeout: next run retries
            plog(f"{slug}: db busy ({e}), skipped")
            continue
        except Exception as e:  # one surprise must not stop the worker
            plog(f"{slug}: {type(e).__name__}: {e}")
            continue
        st["boards"] += 1
        if n is None:
            st["failed"] += 1
    st["requests"] = client.requests
    con.close()
    _merge(agg, st, key, lock)


def feed_worker(db_path, agg, lock, log, force=False, respect_robots=True):
    con = dbm.connect(db_path, migrate=False)
    try:
        st = run_workable_feed(con, Client(min_interval=4.0, timeout=120, respect_robots=respect_robots),
                               log=log, force=force)
    except Exception as e:
        log(f"workable feed failed: {type(e).__name__}: {e}")
        st = new_stats()
    con.close()
    _merge(agg, st, "workable-feed", lock)


def run_due(db_path, max_minutes=12, only=None, details=None, subdomain_workers=1, feed=True,
            force_feed=False, verify=VERIFY_PER_BOARD, respect_robots=True, log=print, force_due=0):
    """Crawl due boards in parallel (one thread per ATS host group) within a time budget.
    Returns (stats, boards_due)."""
    t0 = time.time()
    deadline = t0 + max_minutes * 60 if max_minutes else 0
    con = dbm.connect(db_path)
    due = due_boards(con, only=only, force=force_due)
    con.close()
    groups = {}
    for ats, slug, name in due:
        k = ats if ats in SINGLE_HOST_ATS else f"{ats}#{zlib.crc32(host_key(ats, slug).encode()) % max(1, subdomain_workers)}"
        groups.setdefault(k, (ats, []))[1].append((slug, name))
    agg = new_stats()
    lock = threading.Lock()
    threads = [threading.Thread(target=due_worker, args=(db_path, k, ats, boards, details, deadline, agg, lock, log,
                                                         verify, respect_robots), name=k)
               for k, (ats, boards) in groups.items()]
    if feed and (not only or "workable" in only):
        threads.append(threading.Thread(target=feed_worker, args=(db_path, agg, lock, log, force_feed, respect_robots),
                                        name="workable-feed"))
    log(f"due boards {len(due)} in {len(groups)} worker groups: "
        + ", ".join(f"{k} {len(b)}" for k, (_, b) in sorted(groups.items())))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return agg, len(due)


def start_run(con, mode):
    with con:
        return con.execute("INSERT INTO crawl_runs (started_at, mode) VALUES (?, ?)", (now_iso(), mode)).lastrowid


def finish_run(con, run_id, st, boards_due, t0):
    with con:
        con.execute("UPDATE crawl_runs SET finished_at=?, boards_due=?, boards_crawled=?, boards_failed=?, jobs_seen=?, "
                    "jobs_new=?, closed_missing=?, closed_verified=?, closed_gone=?, closed_stale=?, closed_excluded=?, "
                    "boards_gone=?, feed_jobs=?, requests=?, duration_s=?, notes=? WHERE id=?",
                    (now_iso(), boards_due, st["boards"], st["failed"], st["jobs"], st["new"], st["closed_missing"],
                     st["closed_verified"], st["closed_gone"], st["closed_stale"], st["closed_excluded"],
                     st["boards_gone"], st["feed_jobs"], st["requests"], round(time.time() - t0, 1),
                     json.dumps(st.get("per", {}), sort_keys=True), run_id))


def run_post_passes(con, minutes, log=print):
    """quality, skills, then area/level, incremental, within about `minutes`. Each pass has its own share of the budget
    and always gets it, even when an earlier pass ran long: a pass that overran must never starve the next
    one (in production quality used the whole budget and skills got 0 s every run). Both passes resume
    where a cut-short run stopped. Returns stats."""
    out = {}
    for name, share, fn in (("quality", 0.4, lambda dl: (con.executescript(quality.SCHEMA),
                                                           quality.run(con, deadline=dl, log=log))[1]),
                            ("skills", 0.4, lambda dl: skills_pass.run(con, deadline=dl, log=log)),
                            # area after skills: it reads job_skills.skills as a last fallback
                            ("area", 0.2, lambda dl: area_pass.run(con, deadline=dl, log=log))):
        try:
            out[name] = fn(time.time() + minutes * 60 * share if minutes else None)
            log(f"post pass {name}: {json.dumps(out[name])}")
        except Exception as e:  # a post pass must never break the crawl
            out[name] = {"error": f"{type(e).__name__}: {e}"}
            log(f"post pass {name} failed: {out[name]['error']}")
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)  # Windows console is cp1252
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--due", action="store_true", help="crawl boards whose next_due_at has passed (parallel)")
    ap.add_argument("--subdomain-workers", type=int, default=1,
                    help="--due: threads per ATS whose boards live on their own subdomain (Personio, ...)")
    ap.add_argument("--feed", default="", help="run a global feed now: workable")
    ap.add_argument("--no-feed", action="store_true", help="--due: skip the Workable feed")
    ap.add_argument("--force-due", type=int, default=0,
                    help="--due: take the N boards closest to due even if not due yet (tests, catch-up)")
    ap.add_argument("--verify", type=int, default=VERIFY_PER_BOARD,
                    help="partial boards: unseen listings to check one by one (Workday)")
    ap.add_argument("--exclude", action="append", default=[], help="ats:slug to exclude (aggregator), can repeat")
    ap.add_argument("--reason", default="", help="with --exclude: evidence, stored in companies.status_reason")
    ap.add_argument("--add-jsonld", default="", metavar="URL",
                    help="add a career site with schema.org JobPosting (its jobs listing page) and crawl it once")
    ap.add_argument("--jobs-sitemap", default="", help="--add-jsonld: the site's jobs sitemap (or sitemap index)")
    ap.add_argument("--job-pattern", default="", help="--add-jsonld: regex on the path of job URLs (optional)")
    ap.add_argument("--name", default="", help="--add-jsonld, or a single --board: company name to store "
                                               "(companies.name; default: read from the site)")
    ap.add_argument("--recruiter", action="store_true",
                    help="--add-jsonld: the site publishes openings of other companies (labeled on the web)")
    ap.add_argument("--max-job-pages", type=int, default=jsonld_site.MAX_PAGES,
                    help="--add-jsonld: job pages fetched per run at most")
    ap.add_argument("--discover", type=int, default=0, help="probe N new YC companies and crawl hits")
    ap.add_argument("--ats", default=",".join(DEFAULT_ATS), help="ATS to probe in discovery")
    ap.add_argument("--remote-first", action="store_true", help="probe YC companies tagged Remote first")
    ap.add_argument("--europe-first", action="store_true", help="probe YC companies in Europe first")
    ap.add_argument("--workday-seeds", type=int, default=0, help="probe and crawl N Workday seed sites")
    ap.add_argument("--jazzhr", type=int, default=0, help="crawl N companies from the JazzHR sitemap")
    ap.add_argument("--jazzhr-feed", type=int, default=0, help="JazzHR sitemap file 0..4")
    ap.add_argument("--join", type=int, default=0, help="crawl N companies from the JOIN sitemap")
    ap.add_argument("--join-skip", type=int, default=0, help="skip the first N companies of the JOIN sitemap")
    ap.add_argument("--dover-census", action="store_true", help="count Dover companies/jobs from its sitemap")
    ap.add_argument("--recrawl", action="store_true", help="re-fetch every board already found")
    ap.add_argument("--only", default="", help="with --recrawl/--due: only these ATS (comma list)")
    ap.add_argument("--board", action="append", default=[], help="ats:slug, can repeat")
    ap.add_argument("--workable-details", type=int, default=25)
    ap.add_argument("--details", type=int, default=15,
                    help="detail requests per board for workday, jazzhr and join (descriptions)")
    ap.add_argument("--oracle-details", type=int, default=oracle_ce.DETAILS,
                    help="oracle_ce: detail requests per board per run (new or changed jobs only)")
    ap.add_argument("--max-minutes", type=float, default=0, help="stop starting new boards after N minutes")
    ap.add_argument("--db", default=dbm.DEFAULT_DB)
    ap.add_argument("--post-minutes", type=float, default=4,
                    help="time box for the post-crawl quality + skills passes (0 = no limit)")
    ap.add_argument("--no-post", action="store_true", help="skip the post-crawl quality + skills passes")
    ap.add_argument("--no-robots", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()

    t0 = time.time()
    con = dbm.connect(a.db)  # migrates, and closes jobs of boards in policy.EXCLUDED_BOARDS
    details = {"workable": a.workable_details, "workday": a.details, "jazzhr": a.details, "join": a.details,
               "oracle_ce": a.oracle_details}
    only = [x for x in a.only.split(",") if x]
    mode = "due" if a.due else "recrawl" if a.recrawl else "feed" if a.feed else "board" if a.board else         "add-jsonld" if a.add_jsonld else "exclude" if a.exclude else "discover"
    run_id = start_run(con, mode)
    totals = new_stats()
    totals["closed_excluded"] += dbm.LAST_EXCLUSIONS_CLOSED  # policy.EXCLUDED_BOARDS applied by connect()
    boards_due = None

    for spec in a.exclude:
        ats, slug = spec.split(":", 1)
        n, nj = dbm.exclude_board(con, ats, slug, a.reason or "excluded by hand")
        totals["closed_excluded"] += n
        print(f"excluded {ats}:{slug}: {n} listings, {nj} jobs closed")

    if a.due:
        st, boards_due = run_due(a.db, a.max_minutes, only, details, a.subdomain_workers, feed=not a.no_feed,
                                 verify=a.verify, respect_robots=not a.no_robots,
                                 force_due=a.force_due)
        for k in STAT_KEYS:
            totals[k] += st[k]
        totals["per"] = st.get("per", {})
    else:
        client = Client(respect_robots=not a.no_robots, verbose=True)  # discovery, sitemaps, census, probes
        clients = {}  # board fetches: one client per source, paced by its policy (Workable 4 s)
        crawled = set()

        def out_of_time():
            return a.max_minutes and (time.time() - t0) / 60 > a.max_minutes

        def do(ats, slug, name=None):
            if (ats, slug) in crawled or out_of_time():
                return
            crawled.add((ats, slug))
            client = clients.get(ats)
            if client is None:
                client = clients[ats] = Client(min_interval=policy_for(ats).get("min_interval_s", 1.0),
                                                respect_robots=not a.no_robots, verbose=True)
            n = crawl_board(con, client, ats, slug, name, details, stats=totals, verify=a.verify)
            totals["boards"] += 1
            if n is None:
                totals["failed"] += 1

        if a.feed:
            if a.feed != "workable":
                ap.error("only --feed workable exists")
            st = run_workable_feed(con, Client(min_interval=4.0, timeout=120, respect_robots=not a.no_robots),
                                   force=True)
            for k in STAT_KEYS:
                totals[k] += st[k]
        if a.name and len(a.board) > 1:
            ap.error("--name goes with a single --board")
        for spec in a.board:
            ats, slug = spec.split(":", 1)
            if ats not in REGISTRY:
                ap.error(f"unknown source {ats!r} in --board {spec}")
            ensure_company(con, ats, slug, a.name or None)
            if a.name:
                with con:
                    con.execute("UPDATE companies SET name=? WHERE ats=? AND slug=?", (a.name, ats, slug))
            row = con.execute("SELECT COALESCE(name, board_name) FROM companies WHERE ats=? AND slug=?",
                              (ats, slug)).fetchone()
            do(ats, slug, row[0] if row else None)
        if a.add_jsonld:
            site_client = Client(min_interval=policy_for("jsonld")["min_interval_s"], respect_robots=not a.no_robots,
                                 verbose=True)
            clients["jsonld"] = site_client  # the crawl below reuses it: one pacing clock for the site
            try:
                slug = add_jsonld_site(con, site_client, a.add_jsonld, a.jobs_sitemap or None, a.job_pattern or None,
                                       a.name or None, a.recruiter, a.max_job_pages)
            except ValueError as ex:  # BlockedHost is a ValueError
                ap.error(str(ex))
            if slug:
                do("jsonld", slug, a.name or None)
        if a.dover_census:
            dover_census(con, client)
        if a.workday_seeds:
            for slug in WORKDAY_SEEDS[:a.workday_seeds]:
                if out_of_time():
                    break
                st = probe_and_save(con, client, "workday", slug)
                print(f"workday {slug}: {st}")
                if st == "found":
                    do("workday", slug)
        if a.jazzhr:
            slugs = jazzhr.companies_from_sitemap(client, a.jazzhr_feed, a.jazzhr)
            print(f"jazzhr sitemap {a.jazzhr_feed}: {len(slugs)} companies")
            for slug in slugs:
                ensure_company(con, "jazzhr", slug)
                do("jazzhr", slug)
        if a.join:
            slugs = join.companies_from_sitemap(client, a.join, a.join_skip)
            print(f"join sitemap: {len(slugs)} companies")
            for slug in slugs:
                ensure_company(con, "join", slug)
                do("join", slug)
        if a.discover:
            for c, hit in discover(con, client, a.discover, a.ats.split(","), a.remote_first,
                                   europe_first=a.europe_first):
                if hit:
                    do(hit[0], hit[1], c["name"])
                if out_of_time():
                    break
        if a.recrawl:
            rows = con.execute("SELECT ats, slug, COALESCE(name, board_name) FROM companies "  # YC name first
                               "WHERE status='found' AND ats != 'none'").fetchall()
            for ats, slug, name in rows:
                if ats in REGISTRY and ats not in NOT_CRAWLED_ATS and (not only or ats in only):
                    do(ats, slug, name)
        totals["requests"] += client.requests + sum(c.requests for c in clients.values())

    n, nj = dbm.sweep_stale(con)
    totals["closed_stale"] += n
    finish_run(con, run_id, totals, boards_due, t0)
    if not a.no_post:
        run_post_passes(con, a.post_minutes)
    dt = time.time() - t0
    print(f"\nrun {run_id} ({mode}): boards crawled {totals['boards']} (failed {totals['failed']})"
          + (f" of {boards_due} due" if boards_due is not None else "")
          + f", jobs seen {totals['jobs']}, new {totals['new']}, closed: missing {totals['closed_missing']}, "
          f"verified {totals['closed_verified']}, gone {totals['closed_gone']} ({totals['boards_gone']} boards), "
          f"stale {n} listings/{nj} jobs, excluded {totals['closed_excluded']}; feed jobs {totals['feed_jobs']}; "
          f"requests {totals['requests']} ({totals['requests'] / max(dt / 60, 0.01):.0f}/min), runtime {dt / 60:.1f} min")


if __name__ == "__main__":
    main()
