"""JazzHR (applytojob.com). No slug guessing: companies come from JazzHR's public Google sitemaps
(http://app.jazz.co/feeds/google/xml/0..4, declared in the robots.txt of every applytojob host).

slug = the applytojob subdomain. fetch():
  1. GET https://{slug}.applytojob.com/apply: listing with every open job (title, url, location).
  2. GET up to `details` job pages and read their schema.org JobPosting (description, datePosted
     as a day, address, salary).
robots of applytojob and app.jazz.co: only /cb is disallowed for generic bots.
"""
import html
import re

from net import default_client, FetchError
from sources import jsonld
from sources.common import build_job, Batch
from sources.sitemap import iter_sitemap
from textutil import iso, parse_salary_text, is_date_only

SOURCE = "jazzhr"
FEEDS = ["http://app.jazz.co/feeds/google/xml/%d" % i for i in range(5)]
_HOST_RX = re.compile(r"^https?://([a-z0-9][a-z0-9-]*)\.applytojob\.com/apply/([A-Za-z0-9]+)/", re.I)
_A_RX = re.compile(r'<a href="(https://[a-z0-9-]+\.applytojob\.com/apply/([A-Za-z0-9]+)/[^"]*)"[^>]*>(.*?)</a>', re.S)
_ATTR_RX = re.compile(r"<li><i class=['\"]fa (fa-[a-z-]+)['\"]></i>(.*?)</li>", re.S)
_RES_LOC_RX = re.compile(r'resumator-job-location[^>]*>\s*Location:\s*</span>(.*?)</div>', re.S)
_TITLE_RX = re.compile(r"<title>(.*?)</title>", re.S | re.I)


def listing_url(slug):
    return f"https://{slug}.applytojob.com/apply"


def companies_from_sitemap(client, feed=0, limit=100):
    """Distinct company subdomains in sitemap order, with their job count in the part read."""
    seen = {}
    for loc, _ in iter_sitemap(client, FEEDS[feed]):
        m = _HOST_RX.match(loc)
        if not m:
            continue
        slug = m.group(1).lower()
        if slug not in seen:
            if len(seen) >= limit:
                break
            seen[slug] = 0
        seen[slug] += 1
    return seen


def probe(slug, client):
    status, page = client.get_text(listing_url(slug))
    if status == 200 and "applytojob.com/apply/" not in (page or ""):
        return 404, None
    return status, None


def _clean(s):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s or "")).split())


def parse_listing(page):
    out = Batch()
    m = _TITLE_RX.search(page)
    company = _clean(m.group(1)) if m else ""
    company = re.sub(r"^(?:Jobs at|Careers at|Current Openings at)\s+", "", company, flags=re.I)
    company = re.sub(r"\s*-\s*Career Page$|\s*Jobs$", "", company, flags=re.I)
    for block in page.split('<li class="list-group-item">')[1:]:
        block = block[:4000]
        a = _A_RX.search(block)
        if not a:
            continue
        item = {"url": a.group(1), "code": a.group(2), "title": _clean(a.group(3)), "company": company}
        for icon, val in _ATTR_RX.findall(block):
            if icon == "fa-map-marker":
                item["location"] = _clean(val)
            elif icon == "fa-sitemap":
                item["department"] = _clean(val)
        out.append(item)
    if not out:  # older "resumator" template: <div class="resumator-job ..."> blocks
        for block in page.split('class="resumator-job resumator-jobs-text')[1:]:
            block = block[:3000]
            a = _A_RX.search(block)
            if not a:
                continue
            item = {"url": a.group(1), "code": a.group(2), "title": _clean(a.group(3)), "company": company}
            m = _RES_LOC_RX.search(block)
            if m:
                item["location"] = _clean(m.group(1))
            out.append(item)
    return out


def fetch(slug, client=None, details=10):
    client = client or default_client()
    url = listing_url(slug)
    status, page = client.get_text(url)
    if status != 200 or page is None:
        raise FetchError(status, url)
    out = parse_listing(page)
    del page
    for item in out[:details]:
        st, job_page = client.get_text(item["url"])
        if st == 200 and job_page:
            ld = jsonld.job_posting(job_page)
            if ld:
                item["_ld"] = ld
    return out


def normalize(raw, slug, company_name=None):
    ld = raw.get("_ld") or {}
    locs, hints = jsonld.locations(ld) if ld else ([], [])
    if raw.get("location") and raw["location"] not in locs:
        locs.insert(0, raw["location"])
    text = jsonld.description(ld) if ld else ""
    org = (ld.get("hiringOrganization") or {}).get("name") if isinstance(ld.get("hiringOrganization"), dict) else None
    posted = ld.get("datePosted")
    emp = ld.get("employmentType")
    return build_job(
        SOURCE, slug, raw.get("code"), title=ld.get("title") or raw.get("title"),
        company_name=company_name or org or raw.get("company"), department=raw.get("department"),
        employment_type=", ".join(emp) if isinstance(emp, list) else emp,
        url=raw.get("url"), apply_url=raw.get("url"), posted_at=iso(posted), updated_at=None,
        workplace=jsonld.remote(ld), locations=locs, description=text,
        salary=jsonld.salary(ld) or parse_salary_text(text), country_hints=hints,
        posted_precision="approx" if is_date_only(posted) else "exact")
