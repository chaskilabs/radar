"""Company career sites that publish schema.org JobPosting (source "jsonld"), as JSON-LD or as microdata
(itemscope/itemprop: SAP SuccessFactors Career Site Builder, read by sources/microdata.py).

A board is one site, keyed by its host (slug "niuro.io"). Its config lives in companies.config (JSON),
written by `crawl.py --add-jsonld`:
  {"listing": "https://niuro.io/jobs/",               page that lists the openings (or the site root)
   "sitemap": "https://niuro.io/sitemap-jobs.xml",     optional jobs sitemap or sitemap index
   "pattern": "^/jobs/[^/]+/?$",                       optional regex on path(+query) of job URLs
   "max_pages": 200}                                   job pages fetched per run at most
Job URLs come from (a) the sitemap (urlset, or an index of same-host child sitemaps), else from the
listing page: (b) its JSON-LD ItemList, else its same-host links under the listing path, or
(c) JobPosting objects embedded in the listing page itself (no page fetches then).
Without a pattern, a sitemap URL whose path is a strict prefix of another one (the "/jobs/" index
page next to "/jobs/abc/") is dropped.

Pages: each job page is fetched once and its JobPosting kept in site_pages (db.py). Later runs fetch a
page again only when it is new, its sitemap <lastmod> changed, its last fetch failed, or (no lastmod)
it is older than REFRESH_HOURS; at most max_pages per run, new pages first. Unchanged pages re-emit the
stored raw posting, so crawl.raw_hash sees them unchanged and only touches them.
Expiry: the listing is the complete set of the board, so a job missing from it closes (complete
fetch); a job page answering 404/410, a page without a JobPosting and a validThrough in the past are
left out of the batch and therefore close too. A partial listing (a child sitemap failed, or an
empty sitemap) closes nothing; crawl then checks unseen jobs one by one with check_job.

Politeness: everything goes through net.Client (robots.txt on every host, our User-Agent); policy
min_interval_s 2.0 between requests to the site; only URLs on the board's own host are fetched and
hosts in BLOCKED_DOMAINS (job boards and ATSs whose terms or robots we do not accept) never are.
"""
import hashlib
import html as _html
import json
import re
from urllib.parse import urljoin, urlsplit

import db as dbm
import geo
from net import default_client, FetchError
from sources import jsonld
from sources.common import build_job, Batch, title_company
from textutil import iso, is_date_only, now_iso, DESC_CAP

SOURCE = "jsonld"
USES_DB = True  # crawl.crawl_board passes its sqlite connection (config and page cache)
MAX_PAGES = 200
REFRESH_HOURS = 72.0      # no lastmod: re-read a stored page after this long
GONE_RECHECK_HOURS = 24.0  # a listed page that answered 404/410: look again after this long
MAX_CHILD_SITEMAPS = 10
MAX_URLS = 2000           # job URLs taken from one listing
# Never fetched by this source, whatever a config says (registrable names, any TLD or subdomain).
BLOCKED_DOMAINS = ("indeed", "linkedin", "lnkd", "computrabajo", "bumeran", "getonbrd", "gupy", "breezy",
                   "buk", "factorial", "factorialhr")
EMPLOYMENT = {"FULL_TIME": "Full-time", "PART_TIME": "Part-time", "CONTRACTOR": "Contractor",
              "TEMPORARY": "Temporary", "INTERN": "Internship", "VOLUNTEER": "Volunteer", "PER_DIEM": "Per diem",
              "OTHER": "Other"}
KEEP_KEYS = ("title", "description", "datePosted", "validThrough", "employmentType", "hiringOrganization",
             "jobLocation", "jobLocationType", "applicantLocationRequirements", "baseSalary", "identifier",
             "url", "industry", "occupationalCategory")
_APPLY_RX = re.compile(r"\b(?:apply|aplicar|aplica|postular|post[uú]late|postula|candidat|inscr[ií]b|"
                       r"candidatar|bewerben|solicitar)", re.I)
_A_RX = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.S | re.I)
_HREF_RX = re.compile(r"""\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)
_TAG_RX = re.compile(r"<[^>]+>")
_LANG_RX = re.compile(r"""<html\b[^>]*\blang=["']?([a-zA-Z]{2})\b""", re.I)
_OG_TITLE_RX = re.compile(r"""<meta\s+property=["']og:title["']\s+content=(?:"([^"<>]{1,300})"|'([^'<>]{1,300})')""", re.I)
_SM_BLOCK_RX = re.compile(r"<(url|sitemap)\b[^>]*>(.*?)</\1>", re.S | re.I)
_LOC_RX = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.S | re.I)
_MOD_RX = re.compile(r"<lastmod>\s*(.*?)\s*</lastmod>", re.S | re.I)


class BlockedHost(ValueError):
    """A config or URL points at a host this source must never fetch."""


# ---------------------------------------------------------------- hosts and config

def host_of(url):
    h = (urlsplit(url or "").hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def is_blocked(url):
    labels = host_of(url).split(".")
    return any(lab in BLOCKED_DOMAINS for lab in labels)


def _check(url):
    if not url or urlsplit(url).scheme not in ("http", "https") or not host_of(url):
        raise ValueError(f"not an http(s) URL: {url!r}")
    if is_blocked(url):
        raise BlockedHost(f"host not allowed for the jsonld source: {host_of(url)}")
    return url


def make_config(url, sitemap=None, pattern=None, max_pages=MAX_PAGES):
    """(slug, config) for a site. url: its jobs listing page (or root). Raises ValueError/BlockedHost."""
    _check(url)
    slug = host_of(url)
    if sitemap:
        _check(sitemap)
        if host_of(sitemap) != slug:
            raise ValueError(f"sitemap host {host_of(sitemap)} is not the site host {slug}")
    if pattern:
        re.compile(pattern)
    cfg = {"listing": url, "sitemap": sitemap or None, "pattern": pattern or None,
           "max_pages": int(max_pages or MAX_PAGES)}
    return slug, cfg


def load_config(con, slug):
    if con is None:
        raise ValueError("jsonld: needs the db connection for the board config")
    r = con.execute("SELECT config FROM companies WHERE ats=? AND slug=?", (SOURCE, slug)).fetchone()
    try:
        cfg = json.loads(r[0]) if r and r[0] else None
    except ValueError:
        cfg = None
    if not isinstance(cfg, dict) or not cfg.get("listing"):
        raise ValueError(f"jsonld:{slug} has no config (add it with crawl.py --add-jsonld)")
    for u in (cfg.get("listing"), cfg.get("sitemap")):
        if u:
            _check(u)
    return cfg


def _same_site(url, slug):
    return host_of(url) == slug and urlsplit(url).scheme in ("http", "https") and not is_blocked(url)


def _pathq(url):
    p = urlsplit(url)
    return (p.path or "/") + ("?" + p.query if p.query else "")


def _norm(url):
    """URL without fragment; used as the page key."""
    return url.split("#", 1)[0].strip()


def job_id_for(url):
    """Stable id from the job URL: its path (and query) without slashes at the ends; hashed when long."""
    pq = _pathq(url).strip("/") or "root"
    return pq if len(pq) <= 120 else hashlib.blake2b(pq.encode("utf-8"), digest_size=10).hexdigest()


# ---------------------------------------------------------------- listing

def parse_sitemap(text):
    """(child sitemap urls, [(url, lastmod)]) from a sitemap or sitemap index (regex only, no DTD)."""
    children, urls = [], []
    for tag, body in _SM_BLOCK_RX.findall(text or ""):
        m = _LOC_RX.search(body)
        if not m:
            continue
        loc = _html.unescape(m.group(1)).strip()
        mod = _MOD_RX.search(body)
        if tag.lower() == "sitemap":
            children.append(loc)
        else:
            urls.append((loc, mod.group(1).strip()[:40] if mod else None))
    return children, urls


def _from_sitemap(client, cfg, slug):
    """([(url, lastmod)], complete). Raises FetchError when the sitemap itself fails."""
    st, text = client.get_text(cfg["sitemap"], accept="application/xml,text/xml;q=0.9,*/*;q=0.5")
    if st != 200 or text is None:
        raise FetchError(st, cfg["sitemap"])
    children, urls = parse_sitemap(text)
    complete = bool(children or urls)  # an empty file is not evidence that every job is gone
    for child in children[:MAX_CHILD_SITEMAPS]:
        if not _same_site(child, slug):
            continue
        cst, ctext = client.get_text(child, accept="application/xml,text/xml;q=0.9,*/*;q=0.5")
        if cst != 200 or ctext is None:
            complete = False
            continue
        urls += parse_sitemap(ctext)[1]
    if len(children) > MAX_CHILD_SITEMAPS:
        complete = False
    return urls, complete


def _links(page, base_url):
    out = []
    for attrs, _ in _A_RX.findall(page[:jsonld.MAX_PAGE]):
        m = _HREF_RX.search(attrs)
        if m:
            href = _html.unescape(next(g for g in m.groups() if g is not None)).strip()
            if href and not href.startswith(("#", "mailto:", "javascript:", "tel:")):
                out.append(urljoin(base_url, href))
    return out


def filter_urls(entries, slug, pattern=None, under=None):
    """Keep same-site job URLs: matching `pattern` (regex on path+query), else strictly under the path
    `under` (when given), and never a URL whose path is a strict prefix of another listed one."""
    seen, out = set(), []
    for url, mod in entries:
        url = _norm(url)
        if not _same_site(url, slug) or url in seen:
            continue
        pq = _pathq(url)
        if pattern:
            if not re.search(pattern, pq):
                continue
        elif under and not (pq.startswith(under) and len(pq.rstrip("/")) > len(under.rstrip("/"))):
            continue
        seen.add(url)
        out.append((url, mod))
    if not pattern:
        paths = [urlsplit(u).path.rstrip("/") + "/" for u, _ in out]
        out = [(u, m) for (u, m), p in zip(out, paths)
               if not any(q != p and q.startswith(p) for q in paths)]
    return out[:MAX_URLS]


# ---------------------------------------------------------------- pages

def _trim(ld):
    d = {k: ld[k] for k in KEEP_KEYS if k in ld}
    if isinstance(d.get("description"), str):
        d["description"] = d["description"][:DESC_CAP]
    org = d.get("hiringOrganization")
    if isinstance(org, dict):
        d["hiringOrganization"] = {"name": org.get("name")} if org.get("name") else None
    return d


def apply_link(page, page_url):
    """href of the page's apply link (anchor text "Apply", "Postular", ...), absolute, or None."""
    for attrs, text in _A_RX.findall((page or "")[:jsonld.MAX_PAGE]):
        label = _html.unescape(_TAG_RX.sub(" ", text))
        if not _APPLY_RX.search(label) and not _APPLY_RX.search(attrs):
            continue
        m = _HREF_RX.search(attrs)
        if not m:
            continue
        href = _html.unescape(next(g for g in m.groups() if g is not None)).strip()
        u = urljoin(page_url, href)
        if urlsplit(u).scheme in ("http", "https") and _norm(u) != _norm(page_url):
            return u[:2000]
    return None


def _pick(found, url):
    """The posting of this page: the one whose url is the page, else the first."""
    for ld in found:
        u = ld.get("url")
        if isinstance(u, str) and _norm(u).rstrip("/") == _norm(url).rstrip("/"):
            return ld
    return found[0] if found else None


def raw_for_page(url, page):
    """Raw posting (dict) for a fetched job page, or None when it has no JobPosting."""
    ld = _pick(jsonld.postings(page), url)
    if not ld:
        return None
    d = _trim(ld)
    if not (isinstance(d.get("title"), str) and d["title"].strip()):
        m = _OG_TITLE_RX.search(page or "")  # some SuccessFactors sites omit itemprop="title"
        if m:
            d["title"] = _html.unescape(m.group(1) or m.group(2)).strip()
    out = {"id": job_id_for(url), "url": url, "ld": d, "apply_url": apply_link(page, url)}
    m = _LANG_RX.search(page or "")
    if m:
        out["lang"] = m.group(1).lower()
    return out


def expired(raw, now=None):
    """True when the posting's validThrough is in the past."""
    vt = (raw.get("ld") or {}).get("validThrough")
    if not isinstance(vt, str) or not vt.strip():
        return False
    v = iso(vt.strip())
    if not v or not re.match(r"\d{4}-\d{2}-\d{2}T", v):
        return False
    if is_date_only(vt):  # a day: valid through the end of it
        v = v[:10] + "T23:59:59Z"
    return v < (now or now_iso())


def _hours(a, b):
    try:
        return dbm.hours_between(a, b)
    except (TypeError, ValueError):
        return 1e9


def _due(entry, cached, now):
    """Fetch priority of a listed page (lower first) or None when the stored copy is good."""
    url, lastmod = entry
    if cached is None:
        return 0
    c_mod, c_status, c_raw, c_at = cached
    if c_status in (404, 410):
        return 2 if _hours(c_at, now) >= GONE_RECHECK_HOURS else None
    if c_status != 200:
        return 1  # last fetch failed (5xx, network, robots): try again
    if lastmod and lastmod != c_mod:
        return 1
    if not lastmod and _hours(c_at, now) >= REFRESH_HOURS:
        return 3
    return None


def fetch(slug, client=None, con=None, now=None, max_pages=None):
    """Batch of raw postings of one site. Writes the page cache (short transactions on `con`)."""
    client = client or default_client()
    now = now or now_iso()
    cfg = load_config(con, slug)
    cap = int(max_pages or cfg.get("max_pages") or MAX_PAGES)
    out = Batch()
    listing = cfg["listing"]
    embedded = []
    if cfg.get("sitemap"):
        entries, complete = _from_sitemap(client, cfg, slug)
        entries = filter_urls(entries, slug, cfg.get("pattern"))
    else:
        st, page = client.get_text(listing)
        if st != 200 or page is None:
            raise FetchError(st, listing)
        complete = True
        embedded = jsonld.postings(page)
        if embedded:  # (c) postings embedded in the listing page
            entries = []
        else:  # (b) ItemList, else links under the listing path
            urls = [urljoin(listing, u) for u in jsonld.item_list_urls(page)]
            under = None if urls or cfg.get("pattern") else urlsplit(listing).path or "/"
            urls = urls or _links(page, listing)
            entries = filter_urls([(u, None) for u in urls], slug, cfg.get("pattern"), under)
    if embedded:
        for ld in embedded:
            u = ld.get("url") if isinstance(ld.get("url"), str) else None
            u = _norm(urljoin(listing, u)) if u else None
            if u and not _same_site(u, slug):
                u = None
            ident = ld.get("identifier")
            ident = ident.get("value") if isinstance(ident, dict) else ident
            jid = job_id_for(u) if u else "item/" + hashlib.blake2b(
                f"{ident or ''}|{ld.get('title') or ''}".encode("utf-8"), digest_size=8).hexdigest()
            raw = {"id": jid, "url": u or listing, "ld": _trim(ld), "apply_url": None}
            if not expired(raw, now):
                out.append(raw)
        out.complete = complete
        out.note = f"{len(embedded)} postings embedded in the listing"
        return out

    cache = {r[0]: (r[1], r[2], r[3], r[4]) for r in con.execute(
        "SELECT url, lastmod, http_status, raw, fetched_at FROM site_pages WHERE source=? AND company_slug=?",
        (SOURCE, slug))}
    todo = sorted(((p, (cache.get(u) or (None, None, None, ""))[3] or "", u, m) for u, m in entries
                   for p in [_due((u, m), cache.get(u), now)] if p is not None))
    writes, fetched, gone, nojob = [], 0, 0, 0
    for _, _, url, lastmod in todo[:cap]:
        st, page = client.get_text(url)
        fetched += 1
        if st == 200 and page is not None:
            raw = raw_for_page(url, page)
            nojob += raw is None
            row = (lastmod, 200, json.dumps(raw, sort_keys=True, ensure_ascii=False) if raw else None, now)
        elif st in (404, 410) or st == -3:  # gone, or robots says no: never keep showing it
            gone += st != -3
            row = (lastmod, st, None, now)
        else:  # 429, 5xx, network: keep the stored copy, retry next run
            old = cache.get(url)
            row = (old[0] if old else None, st, old[2] if old else None, old[3] if old else now)
        cache[url] = row
        writes.append((SOURCE, slug, url) + row)
    expired_n = 0
    for url, _ in entries:
        c = cache.get(url)
        if not c or not c[2] or c[1] in (404, 410, -3):
            continue
        try:
            raw = json.loads(c[2])
        except ValueError:
            continue
        if expired(raw, now):
            expired_n += 1
            continue
        out.append(raw)
    listed = {u for u, _ in entries}
    with con:
        con.executemany("INSERT INTO site_pages (source, company_slug, url, lastmod, http_status, raw, fetched_at) "
                        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(source, company_slug, url) DO UPDATE SET "
                        "lastmod=excluded.lastmod, http_status=excluded.http_status, raw=excluded.raw, "
                        "fetched_at=excluded.fetched_at", writes)
        if complete:  # pages no longer listed: forget them
            stale = [u for u in cache if u not in listed]
            con.executemany("DELETE FROM site_pages WHERE source=? AND company_slug=? AND url=?",
                            [(SOURCE, slug, u) for u in stale])
    out.complete = complete
    out.note = (f"{len(entries)} listed, {fetched} pages fetched (cap {cap}), {len(todo) - min(len(todo), cap)} "
                f"left for later, {gone} gone, {nojob} without JobPosting, {expired_n} past validThrough")
    return out


def check_job(url, slug, client):
    """Partial listing: is this job still up? True / False (404, 410, no posting, expired) / None."""
    if not _same_site(url, slug):
        return None
    st, page = client.get_text(url)
    if st in (404, 410):
        return False
    if st != 200 or page is None:
        return None
    raw = raw_for_page(url, page)
    return bool(raw) and not expired(raw)


def probe(url, client):
    """(status, site name) for a listing URL: schema.org Organization name, else hiringOrganization of
    a posting, else the page <title>."""
    _check(url)
    st, page = client.get_text(url)
    if st != 200 or page is None:
        return st, None
    name = jsonld.organization_name(page)
    if not name:
        ld = jsonld.job_posting(page)
        org = (ld or {}).get("hiringOrganization")
        name = org.get("name") if isinstance(org, dict) else None
    return 200, (name or title_company(page))


# ---------------------------------------------------------------- normalize

def _country_names():
    names = {}
    for phrase, tok in geo.PHRASES.items():  # country names come first (geo._build order)
        if len(tok) == 2 and tok.isalpha() and tok not in names:
            names[tok] = phrase.title()
    return names


_NAME_OF = None
# SuccessFactors streetAddress: "Tumbes, PE", "Callao, PE, 07001" (postal code) or a bare "NI".
_SF_CC_RX = re.compile(r"^(?:(.{1,80}?),\s*)?([A-Z]{2})(?:,\s*\d[\d-]{2,9})?$")


def _place_name(x):
    """Country/place name from an applicantLocationRequirements item ("Chile", "CL", {name, ...})."""
    global _NAME_OF
    if isinstance(x, dict):
        addr = x.get("address")
        x = x.get("name") or x.get("identifier") or (addr.get("addressCountry") if isinstance(addr, dict) else None)
    if isinstance(x, dict):
        x = x.get("name") or x.get("identifier")
    if not isinstance(x, str) or not x.strip():
        return None, None
    x = _html.unescape(x.strip())
    if len(x) == 2 and x.isalpha() and x.upper() in geo.ISO2:
        if _NAME_OF is None:
            _NAME_OF = _country_names()
        return _NAME_OF.get(x.upper(), x.upper()), x.upper()
    return x[:120], None


def _job_locations(ld, lang=None):
    """(location strings, country hints) from jobLocation: 'City, Region, Country'. `lang`: the page's
    language (2 letters), used only to read an ambiguous SuccessFactors "City, CO" as a country."""
    locs, hints = [], []
    for place in jsonld._as_list(ld.get("jobLocation")):
        addr = place.get("address") if isinstance(place, dict) else None
        if isinstance(addr, list):
            addr = next((a for a in addr if isinstance(a, dict)), None)
        if isinstance(addr, str):
            locs.append(_html.unescape(addr)[:200])
            continue
        if not isinstance(addr, dict):
            if isinstance(place, dict) and isinstance(place.get("name"), str):
                locs.append(_html.unescape(place["name"])[:200])
            continue
        country = addr.get("addressCountry")
        if isinstance(country, dict):
            country = country.get("name") or country.get("identifier")
        cname, code = _place_name(country) if country else (None, None)
        if cname and not code:  # a country written out ("Colombia", "United States") is also a hint
            tok = geo.PHRASES.get(cname.strip().lower())
            code = tok if isinstance(tok, str) and tok in geo.ISO2 else None
        region = addr.get("addressRegion")
        if cname and isinstance(region, str) and len(region.strip()) <= 4:
            # Next to a country, a short region is noise that the classifier misreads as a US state:
            # SuccessFactors truncates regions to 4 letters ("Bogota, DC, Colombia", "Perth, WA, Australia").
            region = None
        parts = [addr.get("addressLocality"), region, cname]
        name = ", ".join(_html.unescape(str(p)) for p in parts if isinstance(p, str) and p.strip())
        if not name and isinstance(addr.get("streetAddress"), str):
            name = _html.unescape(addr["streetAddress"].strip())  # SuccessFactors: streetAddress "Peru" only
            # SuccessFactors also writes "Tumbes, PE" / "Bogota, CO" (city + ISO-2 country). A code that can also
            # be a US state or Canadian province ("Denver, CO") is read as the country only on a Spanish or
            # Portuguese page.
            m = _SF_CC_RX.match(name)
            amb = m and (m.group(2) in geo.US_STATES or m.group(2) in geo.CA_PROVINCES)
            if m and m.group(2) in geo.ISO2 and (not amb or lang in ("es", "pt")):
                cname, code = _place_name(m.group(2))
                name = f"{m.group(1).strip()}, {cname}" if m.group(1) else cname
        if name:
            locs.append(name[:200])
        if code:
            hints.append(code)
    return locs, hints


def _employment(v):
    vals = [x for x in jsonld._as_list(v) if isinstance(x, str) and x.strip()]
    return ", ".join(dict.fromkeys(EMPLOYMENT.get(x.strip().upper().replace("-", "_").replace(" ", "_"), x.strip())
                                   for x in vals)) or None


def normalize(raw, slug, company_name=None):
    ld = raw.get("ld") or {}
    is_remote = jsonld.remote(ld) == "remote"
    office, hints = _job_locations(ld, raw.get("lang"))
    applicant, codes = [], []
    for req in jsonld._as_list(ld.get("applicantLocationRequirements")):
        name, code = _place_name(req)
        if name:
            applicant.append(name)
        if code:
            codes.append(code)
    # Remote with applicantLocationRequirements: those countries are who can apply; an office address
    # would only add a wrong country, so it stays out of the classified locations.
    locs = applicant if (is_remote and applicant) else (applicant + office)
    hints = codes if (is_remote and applicant) else (codes + hints)
    org = ld.get("hiringOrganization")
    org_name = org.get("name") if isinstance(org, dict) else org if isinstance(org, str) else None
    org_name = _html.unescape(org_name.strip())[:120] if isinstance(org_name, str) and org_name.strip() else None
    posted = ld.get("datePosted")
    title = ld.get("title") if isinstance(ld.get("title"), str) else ""
    return build_job(
        SOURCE, slug, raw.get("id"), title=_html.unescape(title), company_name=org_name or company_name,
        employment_type=_employment(ld.get("employmentType")),
        url=raw.get("url"), apply_url=raw.get("apply_url") or raw.get("url"),
        posted_at=iso(posted) if posted else None, updated_at=None,
        workplace="remote" if is_remote else None, locations=locs, description=jsonld.description(ld),
        salary=jsonld.salary(ld), country_hints=hints,
        location_raw=" | ".join(dict.fromkeys(locs + office)) or None,  # office shown, not classified
        posted_precision="approx" if is_date_only(posted) else "exact")
