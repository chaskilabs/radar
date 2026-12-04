"""Board discovery at scale from the Common Crawl URL index, then one polite probe per board.

Why Common Crawl: it is a public, free web archive whose terms allow reuse, and its URL index lists
every page it captured on the ATS hosts (boards.greenhouse.io/{slug}, jobs.lever.co/{slug}, ...).
The board slug is in the URL. The index server (index.commoncrawl.org) times out (504) for these
queries, so we read the raw index files from data.commoncrawl.org instead:

  1. cluster.idx (~100 MB, sorted by SURT key, one line per block of ~3000 captures) is binary
     searched with HTTP Range requests of 64 KB; only the lines of the wanted host are read.
  2. A block whose first key and the next block's first key belong to the same board holds only
     that board: it is NOT downloaded. Only blocks that span a board boundary are fetched (one
     gzip member of ~250 KB each, by Range) and their keys parsed.

robots.txt of index.commoncrawl.org and data.commoncrawl.org says "Disallow: /" with the comment
"this disallow is for crawlers. of course you are welcome to download our data via https" (and
"doesn't mean that you should not talk to the CDX API"). So Common Crawl files are read without a
robots check, at 1 request per second. Every ATS request still goes through net.Client (robots,
1 req/s per host, generic User-Agent).

Candidates go to the `discovery_candidates` table (created here, not in db.py). Probe results go to
`companies` like every other discovery path, so nothing is probed twice.

Usage:
  python discover.py harvest --ats greenhouse,lever,ashby [--crawl CC-MAIN-2026-47]
  python discover.py probe --ats greenhouse,lever,ashby --limit 3000 --max-minutes 120
  python discover.py status
"""
import argparse
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from urllib.parse import unquote

import db as dbm
from net import Client, FetchError
from policy import USER_AGENT
from sources import REGISTRY
from textutil import now_iso

CC_DATA = "https://data.commoncrawl.org/"
DEFAULT_CRAWL = "CC-MAIN-2026-47"

# SURT host prefixes per ATS. SURT reverses the host ("boards.greenhouse.io" -> "io,greenhouse,boards")
# and lowercases the whole key. All four API slugs below accept lowercase (checked 2026-12-03:
# Lever is case-sensitive and its slugs are lowercase; Ashby, Greenhouse and Workday accept any case).
TARGETS = {
    "greenhouse": ["io,greenhouse,boards)/", "io,greenhouse,job-boards)/"],
    "lever": ["co,lever,jobs)/"],
    "ashby": ["com,ashbyhq,jobs)/"],
    "workable": ["com,workable,apply)/"],
    "recruitee": ["com,recruitee,"],
    "teamtailor": ["com,teamtailor,"],
    "personio": ["de,personio,jobs,"],
    "workday": ["com,myworkdayjobs,"],
    # Added 2026-12-03: one company per subdomain, same rule as Recruitee/Teamtailor.
    "pinpoint": ["com,pinpointhq,"],
    "bamboohr": ["com,bamboohr,"],
    "hiringroom": ["com,hiringroom,"],
    "solides": ["br,com,solides,vagas,"],
}
# Subdomain ATS: number of SURT host labels of a board host ("com,recruitee,bunq" = 3).
SUB_LABELS = {"recruitee": 3, "teamtailor": 3, "personio": 4, "pinpoint": 3, "bamboohr": 3, "hiringroom": 3,
              "solides": 5}
# Per-ATS subdomains that are pages of the vendor itself, never a company (seen in the index).
_SUB_STOP_ATS = {
    "bamboohr": {"documentation", "newsroom", "apiam", "marketplace-api", "partners", "status", "developers",
                 "api", "app", "www2", "go", "learn", "training", "info", "events", "resources"},
    "hiringroom": {"demohr", "demo", "app", "vacantes", "landing", "ayuda"},
    "solides": {"auth", "perfil", "staging", "api", "www"},
    "pinpoint": {"app", "developers", "support", "status", "www"},
}

_SLUG_RX = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}")
_SUB_RX = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_LOCALE_RX = re.compile(r"^[a-z]{2}(-[a-z]{2,4})?$")
_WD_RX = re.compile(r"^wd\d{1,3}$")
_FILE_RX = re.compile(r"\.(txt|xml|ico|js|css|png|jpe?g|svg|gif|json|webp|woff2?|map|php|html?)$")
# First path segments that are pages of the ATS itself, not a company board.
_PATH_STOP = {
    "greenhouse": {"embed", "api", "assets", "static", "v1", "favicon.ico", "robots.txt", "sitemap.xml",
                   "job_app", "jobs", "users", "login", "cdn-cgi", "privacy", "terms", "_next"},
    "lever": {"api", "assets", "static", "favicon.ico", "robots.txt", "sitemap.xml", "_next", "cdn-cgi",
              "login", "search", "lever", "jobs"},
    "ashby": {"api", "b", "meeting", "_next", "static", "favicon.ico", "robots.txt", "sitemap.xml",
              "cdn-cgi", "embed", "jobs", "careers"},
    "workable": {"j", "api", "assets", "static", "_next", "cdn-cgi", "favicon.ico", "robots.txt",
                 "sitemap.xml", "careers", "embed", "oauth", "signin", "login"},
}
_SUB_STOP = {"www", "app", "api", "help", "support", "blog", "status", "docs", "career", "careers",
             "jobs", "assets", "cdn", "static", "mail", "admin", "login", "sso", "auth", "go", "info",
             "developer", "developers", "partners", "marketplace", "shop", "community", "academy"}
_WD_SITE_STOP = {"wday", "job", "details", "robots.txt", "sitemap.xml", "favicon.ico", "cdn-cgi", "login", "assets"}


def _split(key):
    """SURT key -> (host labels in SURT order, path without leading '/', query)."""
    host, _, rest = key.partition(")")
    host = host.split(":", 1)[0]  # drop a port
    path, _, query = rest.partition("?")
    return host.split(","), path.lstrip("/"), query


def slug_from_surt(ats, key):
    """Board slug in our REGISTRY format from a SURT key, or None.
    Returns (slug, boundary) where boundary is the length of the key prefix that pins this board:
    two keys sharing that prefix belong to the same board."""
    labels, path, query = _split(key)
    head_len = key.find(")") + 2  # up to and including ")/"
    if ats in _PATH_STOP:
        seg = path.split("/", 1)[0]
        if ats == "greenhouse" and seg == "embed":
            m = re.search(r"(?:^|&)for=([^&]+)", query)
            if m:
                s = unquote(m.group(1)).strip().lower()
                return (s, None) if _SLUG_RX.fullmatch(s) else None
            return None
        seg = unquote(seg).strip().lower()
        if not seg or seg in _PATH_STOP[ats] or _FILE_RX.search(seg) or not _SLUG_RX.fullmatch(seg):
            return None
        end = head_len + len(path.split("/", 1)[0])
        # The boundary includes the delimiter after the slug ("/acme/"). A key that ends at the slug
        # ("/acme") pins nothing: "/acme-co" sorts between "/acme" and "/acme/jobs".
        return seg, (end + 1 if len(key) > end else None)
    if ats in SUB_LABELS:
        if len(labels) != SUB_LABELS[ats]:
            return None
        sub = labels[-1]
        if sub in _SUB_STOP or sub in _SUB_STOP_ATS.get(ats, ()) or not _SUB_RX.fullmatch(sub):
            return None
        return sub, key.find(")") + 1  # "com,recruitee,bunq)": the ")" closes the host
    if ats == "workday":
        if len(labels) != 4 or not _WD_RX.match(labels[2]):
            return None
        tenant, wd = labels[3], labels[2]
        if not _SUB_RX.fullmatch(tenant) or tenant in _SUB_STOP:
            return None
        segs = [s for s in path.split("/") if s]
        if segs and _LOCALE_RX.match(segs[0]) and len(segs) > 1:
            segs = segs[1:]
        if not segs:
            return None
        site = unquote(segs[0]).strip().lower()
        if site in _WD_SITE_STOP or _FILE_RX.search(site) or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,80}", site):
            return None
        return f"{tenant}.{wd}/{site}", None  # locale prefix varies: never skip blocks on Workday keys
    return None


def same_board(ats, k1, k2):
    """True when every key sorted between k1 and k2 must belong to the same board, so the block
    starting at k1 (ending before k2) need not be downloaded."""
    a, b = slug_from_surt(ats, k1), slug_from_surt(ats, k2)
    if not a or not b or a[0] != b[0] or a[1] is None:
        return False
    n = a[1]
    return k1[:n] == k2[:n]


def parse_cluster_line(line):
    """'surt ts<TAB>cdx-00012.gz<TAB>offset<TAB>length<TAB>n' -> (surt, file, offset, length)."""
    parts = line.split("\t")
    if len(parts) < 4:
        return None
    return parts[0].split(" ", 1)[0], parts[1], int(parts[2]), int(parts[3])


def keys_from_block(data):
    """One gzip member of a cdx-*.gz file -> SURT keys (first field of each line)."""
    text = zlib.decompress(data, 31).decode("utf-8", "replace")
    for line in text.splitlines():
        k = line.split(" ", 1)[0]
        if k:
            yield k


class CCFetch:
    """Range reads from data.commoncrawl.org, 1 request per second, generic UA. No robots check:
    see the module docstring for why that is what Common Crawl asks for."""

    def __init__(self, crawl=DEFAULT_CRAWL, min_interval=1.0, timeout=60):
        self.base = f"{CC_DATA}cc-index/collections/{crawl}/indexes/"
        self.min_interval, self.timeout = min_interval, timeout
        self._last = 0.0
        self.requests = 0
        self.bytes = 0
        self.size = None

    def get(self, name, start, end):
        for attempt in range(4):
            d = self.min_interval - (time.monotonic() - self._last)
            if d > 0:
                time.sleep(d)
            self._last = time.monotonic()
            self.requests += 1
            req = urllib.request.Request(self.base + name, headers={
                "User-Agent": USER_AGENT, "Range": f"bytes={start}-{end}"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    cr = r.headers.get("Content-Range") or ""
                    if "/" in cr and cr.rsplit("/", 1)[1].isdigit():
                        self.size = self.size or int(cr.rsplit("/", 1)[1])
                    body = r.read(end - start + 2)
                    self.bytes += len(body)
                    return body
            except urllib.error.HTTPError as e:
                e.close()
                if e.code == 416:
                    return b""
                if e.code not in (429, 500, 502, 503, 504):
                    raise
            except OSError:
                pass
            time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"Common Crawl range read failed: {name} {start}-{end}")


def _first_line_after(cc, pos, chunk=65536):
    """(key, line_start_offset) of the first full cluster.idx line starting after byte pos."""
    data = cc.get("cluster.idx", pos, pos + chunk - 1)
    if pos > 0:
        nl = data.find(b"\n")
        if nl < 0:
            return None, pos
        start = pos + nl + 1
        data = data[nl + 1:]
    else:
        start = pos
    line = data.split(b"\n", 1)[0].decode("utf-8", "replace")
    p = parse_cluster_line(line)
    return (p[0] if p else None), start


def cluster_entries(cc, prefix, log=print):
    """All cluster.idx entries whose block may hold keys starting with `prefix` (the entry just
    before the first matching key included). Binary search with Range reads, then a forward scan."""
    if cc.size is None:
        cc.get("cluster.idx", 0, 0)
    lo, hi = 0, cc.size
    while hi - lo > 65536:
        mid = (lo + hi) // 2
        key, _ = _first_line_after(cc, mid)
        if key is None or key >= prefix:
            hi = mid
        else:
            lo = mid
    out, pos, buf, prev = [], lo, b"", None
    if lo > 0:
        first = cc.get("cluster.idx", lo, lo + 65535)
        nl = first.find(b"\n")
        buf, pos = first[nl + 1:], lo + len(first)
    while True:
        if b"\n" not in buf:
            more = cc.get("cluster.idx", pos, pos + 262143)
            if not more:
                break
            buf += more
            pos += len(more)
            continue
        line, buf = buf.split(b"\n", 1)
        p = parse_cluster_line(line.decode("utf-8", "replace"))
        if not p:
            continue
        if p[0] < prefix:
            prev = p
            continue
        if prev is not None:
            out.append(prev)
            prev = None
        out.append(p)
        if not p[0].startswith(prefix):
            break  # first block starting past the host: kept only as the end bound of the last one
    log(f"  {prefix}: {len(out)} index blocks")
    return out


def harvest_prefix(cc, ats, prefix, log=print):
    """Counter-like dict slug -> captures for one SURT prefix."""
    entries = cluster_entries(cc, prefix, log)
    found, fetched, skipped = {}, 0, 0
    for i, (key, fname, off, length) in enumerate(entries):
        if key > prefix and not key.startswith(prefix):
            continue  # this block starts past the host: it only bounds the previous one
        nxt = entries[i + 1][0] if i + 1 < len(entries) else None
        if nxt and key.startswith(prefix) and same_board(ats, key, nxt):
            s = slug_from_surt(ats, key)[0]
            found[s] = found.get(s, 0) + 3000
            skipped += 1
            continue
        try:
            data = cc.get(fname, off, off + length - 1)
            keys = keys_from_block(data)
        except Exception as e:  # a bad block must not stop the harvest
            log(f"  block {fname}@{off} failed: {type(e).__name__}: {e}")
            continue
        fetched += 1
        for k in keys:
            if k.startswith(prefix):
                r = slug_from_surt(ats, k)
                if r:
                    found[r[0]] = found.get(r[0], 0) + 1
        if fetched % 25 == 0:
            log(f"  {prefix} blocks fetched {fetched}, skipped {skipped}, slugs {len(found)}")
    log(f"  {prefix}: blocks fetched {fetched}, skipped {skipped}, slugs {len(found)}")
    return found


CAND_SCHEMA = """
CREATE TABLE IF NOT EXISTS discovery_candidates (
  ats TEXT NOT NULL,
  slug TEXT NOT NULL,
  origin TEXT,          -- e.g. commoncrawl:CC-MAIN-2026-47
  hits INTEGER,         -- captures seen in the index (a rough size signal, used for ordering)
  added_at TEXT,
  PRIMARY KEY (ats, slug)
);
"""


def ensure_schema(con):
    con.executescript(CAND_SCHEMA)


def save_candidates(con, ats, counts, origin):
    """Upsert candidates. Returns how many are new to both tables (not yet probed)."""
    ensure_schema(con)
    known = {r[0].lower() for r in con.execute("SELECT slug FROM companies WHERE ats=?", (ats,))}
    known |= {r[0].lower() for r in con.execute("SELECT slug FROM discovery_candidates WHERE ats=?", (ats,))}
    new = 0
    t = now_iso()
    with con:
        for slug, n in counts.items():
            cur = con.execute("INSERT INTO discovery_candidates (ats, slug, origin, hits, added_at) "
                              "VALUES (?,?,?,?,?) ON CONFLICT(ats, slug) DO UPDATE SET "
                              "hits=MAX(hits, excluded.hits)", (ats, slug, origin, n, t))
            if cur.rowcount and slug.lower() not in known:
                new += 1
    return new


def pending(con, ats, limit):
    """Candidates of one ATS not yet in `companies` (case-insensitive), biggest first."""
    ensure_schema(con)
    return [r[0] for r in con.execute(
        "SELECT d.slug FROM discovery_candidates d WHERE d.ats=? AND NOT EXISTS "
        "(SELECT 1 FROM companies c WHERE c.ats=d.ats AND lower(c.slug)=lower(d.slug)) "
        "ORDER BY d.hits DESC, d.slug LIMIT ?", (ats, limit))]


def _status_word(status):
    return "found" if status == 200 else "not_found" if status in (404, 410, 422) else \
        "blocked" if status == -3 else "error"


def probe_and_crawl(con, client, ats, slug, details, log=print):
    """One polite GET confirms the board. Ashby and Lever: the fetch itself is the probe (same
    endpoint), so a hit costs no extra request. Others: probe, then crawl on a hit.
    Returns (status_word, jobs_seen or None)."""
    import crawl as crawlmod
    mod = REGISTRY[ats]
    if ats in ("ashby", "lever"):
        try:
            raws = mod.fetch(slug, client)
        except FetchError as e:
            st = _status_word(e.status)
            dbm.save_company(con, ats, slug, st, e.status)
            con.commit()
            return st, None
        dbm.save_company(con, ats, slug, "found", 200)
        con.commit()
        return "found", crawlmod.crawl_board(con, client, ats, slug, None, details, log=log, raws=raws)
    status, board_name = mod.probe(slug, client)
    st = _status_word(status)
    dbm.save_company(con, ats, slug, st, status, None, None, board_name)
    con.commit()
    if st != "found":
        return st, None
    return st, crawlmod.crawl_board(con, client, ats, slug, board_name, details, log=log)


# Seconds between requests to the same host, per ATS. Workable answered 429 at 1 req/s on
# 2026-12-03 (board list + detail requests), so it gets a slower pace.
MIN_INTERVAL = {"workable": 4.0}


def probe_worker(db_path, ats, limit, details, deadline, stats, lock, log):
    con = dbm.connect(db_path)
    client = Client(min_interval=MIN_INTERVAL.get(ats, 1.0))
    import crawl as crawlmod
    # A run stopped between "board confirmed" and "board crawled" leaves found boards never crawled:
    # crawl those first, so stopping and restarting a probe run never loses a board. Boards whose
    # crawl hit a rate limit (429) or a network error are retried here too.
    for slug, name in con.execute("SELECT slug, COALESCE(name, board_name) FROM companies WHERE ats=? AND "
                                  "status='found' AND (last_crawled_at IS NULL OR crawl_status IN ('error 429', 'error -1'))",
                                  (ats,)).fetchall():
        if deadline and time.time() > deadline:
            break
        crawlmod.crawl_board(con, client, ats, slug, name, details, log=lambda m: log(f"[{ats}] {m.strip()}"))
    todo = pending(con, ats, limit)
    log(f"[{ats}] {len(todo)} candidates to probe")
    for i, slug in enumerate(todo, 1):
        if deadline and time.time() > deadline:
            log(f"[{ats}] time limit reached after {i - 1}")
            break
        try:
            st, n = probe_and_crawl(con, client, ats, slug, details,
                                    log=lambda m: log(f"[{ats}] {m.strip()}"))
        except sqlite3.OperationalError as e:  # locked for > busy_timeout: skip, retry next run
            log(f"[{ats}] {slug}: db busy ({e}), skipped")
            continue
        except Exception as e:  # one surprise must not stop the worker
            log(f"[{ats}] {slug}: {type(e).__name__}: {e}")
            continue
        with lock:
            s = stats.setdefault(ats, {"probed": 0, "found": 0, "jobs": 0, "failed": 0})
            s["probed"] += 1
            if st == "found":
                s["found"] += 1
                if n is None:
                    s["failed"] += 1
                else:
                    s["jobs"] += n
        if st == "found":
            log(f"[{ats}] {i}/{len(todo)} {slug}: {n} jobs")
        elif i % 50 == 0:
            log(f"[{ats}] {i}/{len(todo)} probed ({stats[ats]['found']} found)")
    log(f"[{ats}] done: {stats.get(ats)}; requests {client.requests}")
    con.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["harvest", "probe", "status"])
    ap.add_argument("--ats", default="greenhouse,lever,ashby")
    ap.add_argument("--crawl", default=DEFAULT_CRAWL, help="Common Crawl collection id")
    ap.add_argument("--limit", type=int, default=500, help="probe: candidates per ATS")
    ap.add_argument("--max-minutes", type=float, default=0, help="probe: stop starting boards after N minutes")
    ap.add_argument("--details", type=int, default=5, help="detail requests per board (workday, workable)")
    ap.add_argument("--db", default=dbm.DEFAULT_DB)
    a = ap.parse_args()
    ats_list = [x for x in a.ats.split(",") if x]
    for x in ats_list:
        if x not in TARGETS:
            ap.error(f"unknown ats {x}; choose from {', '.join(TARGETS)}")
    lock = threading.Lock()

    def log(m):
        with lock:
            print(m, flush=True)

    t0 = time.time()
    if a.cmd == "harvest":
        con = dbm.connect(a.db)
        cc = CCFetch(a.crawl)
        for ats in ats_list:
            counts = {}
            for prefix in TARGETS[ats]:
                for s, n in harvest_prefix(cc, ats, prefix, log).items():
                    counts[s] = counts.get(s, 0) + n
            new = save_candidates(con, ats, counts, "commoncrawl:" + a.crawl)
            log(f"{ats}: {len(counts)} slugs in the index, {new} new (not a candidate nor probed before)")
        log(f"Common Crawl requests {cc.requests}, {cc.bytes / 1e6:.1f} MB, {(time.time() - t0) / 60:.1f} min")
    elif a.cmd == "probe":
        deadline = t0 + a.max_minutes * 60 if a.max_minutes else 0
        details = {k: a.details for k in ("workable", "workday", "bamboohr", "hiringroom")}
        stats = {}
        # One thread per ATS: each ATS is a different host (Workday: one tenant host at a time),
        # so 1 req/s per host holds; each thread has its own Client and sqlite connection.
        threads = [threading.Thread(target=probe_worker, args=(a.db, ats, a.limit, details, deadline,
                                                               stats, lock, log)) for ats in ats_list]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        log(f"probe summary: {stats}; runtime {(time.time() - t0) / 60:.1f} min")
    else:
        con = dbm.connect(a.db)
        ensure_schema(con)
        for ats, n, todo in con.execute(
                "SELECT d.ats, COUNT(*), SUM(NOT EXISTS (SELECT 1 FROM companies c WHERE c.ats=d.ats "
                "AND lower(c.slug)=lower(d.slug))) FROM discovery_candidates d GROUP BY 1"):
            print(f"{ats:12s} candidates {n:7d}  not probed yet {todo:7d}")


if __name__ == "__main__":
    main()
