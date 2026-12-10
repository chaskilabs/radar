"""HiringRoom (Argentina, LATAM): company career sites https://{slug}.hiringroom.com/jobs

No JSON feed and no JSON-LD. The listing page is server-rendered HTML (20 vacancies per page, each a
card: /jobs/get_vacancy/{id}, title, location, area, tags such as Full-time / Remoto / Hibrido);
further pages come from the same POST the page itself makes (/jobs/getVacanciesForPortal/{n} with
typePortal from the page and selectedPage=n, JSON
with the cards in data.htmlContent). Detail page /jobs/get_vacancy/{id}: description
(div.job-description-content). No posted date anywhere: posted_precision stays unknown.

New template (2026-12, a Next.js "portal"; /jobs answers 302 to /portal): no vacancyDataContainer;
/portal/jobs?page={n} lists 10 vacancies per page as a schema.org ItemList of JobPosting in JSON-LD
(title, jobLocation address string, datePosted day, employmentType, sometimes validThrough, url
.../jobs/get_vacancy/{id}) and numberOfItems is the board total. A page past the end has an empty list.
The description comes with the listing, so no detail requests; postings whose validThrough has passed
are dropped (the portal still lists some from 2025).

robots: {slug}.hiringroom.com/robots.txt is 404 (nothing disallowed); hiringroom.com allows / except
/demo/api-next/ and /home/api-next/. Checked every run by the client.
Terms (hiringroom.com/hiringroom/terminos_y_condiciones) say unauthorized "reproduccion y/o
comercializacion" of the site Content is illegal, so the source is link_only (policy.py): we keep
title, location, eligibility and the link, never the description. Page HTML is untrusted: only fixed
regexes, nothing in it is followed except the vacancy links of the same host.
"""
import html
import json
import re
from urllib.parse import urlencode

from net import default_client, FetchError
from sources import jsonld
from sources.common import build_job, Batch, detail_window, title_company
from sources.jsonld_site import EMPLOYMENT
from textutil import iso, is_date_only, now_iso

SOURCE = "hiringroom"
LIST = "https://{slug}.hiringroom.com/jobs"
MORE = "https://{slug}.hiringroom.com/jobs/getVacanciesForPortal/{page}"
JOB = "https://{slug}.hiringroom.com/jobs/get_vacancy/{id}"
PORTAL = "https://{slug}.hiringroom.com/portal/jobs?page={page}"
MAX_PAGES = 25
PORTAL_MAX_PAGES = 60  # 10 per page
_VID_RX = re.compile(r"/jobs/get_vacancy/([0-9a-f]{8,40})/?$")
_CARD_RX = re.compile(r'<a href="/jobs/get_vacancy/([0-9a-f]{8,40})"(.*?)</a>', re.S)
_TITLE_RX = re.compile(r'name__vacancy[^>]*>(.*?)</h4>', re.S)
_LOC_RX = re.compile(r'hr-Location-pin[^>]*></i>(.*?)</span>', re.S)
_AREA_RX = re.compile(r'hr-Work-area[^>]*></i>(.*?)</span>', re.S)
_TAG_RX = re.compile(r'tag-vacancy[^>]*>\s*<i class="([^"]*)"[^>]*></i>(.*?)</span>', re.S)
_TOTAL_RX = re.compile(r'\d+\s*-\s*\d+\s+de\s+(\d+)\s+vacantes', re.I)
# the page script posts these back for the next pages (main.js getQueryParams)
_PORTAL_RX = re.compile(r"""typePortal\s*=\s*["']([a-z_]{1,30})["']""")
_SITE_RX = re.compile(r"""microSiteId\s*=\s*["']([A-Za-z0-9_-]{1,64})["']""")
_DESC_RX = re.compile(r'class="[^"]*job-description-content[^"]*">(.*?)</div>', re.S)
WORKPLACE = {"remoto": "remote", "remote": "remote", "hibrido": "hybrid", "híbrido": "hybrid",
             "hybrid": "hybrid", "presencial": "onsite", "on-site": "onsite", "onsite": "onsite"}


_NAME_RX = re.compile(r"<title[^>]*>[^<]{0,3}?Oportunidades de (?:Empleo|Trabajo) en\s+([^<]{1,120}?)\s*!?\s*</title>", re.I | re.S)


def company_name_of(page):
    """'<title>Oportunidades de Empleo en KPMG en Peru!</title>' -> 'KPMG en Peru'; else the generic
    title reader."""
    m = _NAME_RX.search((page or "")[:200000])
    if m:
        return " ".join(html.unescape(m.group(1)).split())[:120] or None
    return title_company(page)


def _clean(s):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s or "")).split())


def parse_cards(page):
    out = []
    for vid, body in _CARD_RX.findall(page or ""):
        body = body[:6000]
        t = _TITLE_RX.search(body)
        if not t:
            continue
        item = {"id": vid, "title": _clean(t.group(1))}
        m = _LOC_RX.search(body)
        if m:
            item["location"] = _clean(m.group(1))
        m = _AREA_RX.search(body)
        if m:
            item["area"] = _clean(m.group(1))
        tags = []
        for icon, val in _TAG_RX.findall(body):
            v = _clean(val)
            if "hr-Clock" in icon:
                item["type"] = v
            elif "hr-Company" in icon or "hr-Remote" in icon:
                item["modality"] = v
            elif v:
                tags.append(v)
        if tags:
            item["tags"] = tags
        out.append(item)
    return out


def _employment(v):
    vals = [x.strip() for x in jsonld._as_list(v) if isinstance(x, str) and x.strip()]
    return ", ".join(dict.fromkeys(EMPLOYMENT.get(x.upper().replace("-", "_").replace(" ", "_"), x)
                                   for x in vals)) or None


def _expired(valid_through, now):
    if not isinstance(valid_through, str) or not valid_through.strip():
        return False
    v = iso(valid_through.strip())
    if not v or not re.match(r"\d{4}-\d{2}-\d{2}T", v):
        return False
    if is_date_only(valid_through):  # a day: valid through the end of it
        v = v[:10] + "T23:59:59Z"
    return v < now


def parse_portal(page, now=None):
    """New template page -> (total or None when the page has no ItemList, company, items, expired count)."""
    now = now or now_iso()
    total, items, expired = None, [], 0
    for b in jsonld.blocks(page):
        for d in jsonld._walk(b):
            if "ItemList" not in jsonld._types(d):
                continue
            n = d.get("numberOfItems")
            total = n if isinstance(n, int) and n >= 0 else (total or 0)
            for el in jsonld._as_list(d.get("itemListElement")):
                ld = el.get("item") if isinstance(el, dict) else None
                if not isinstance(ld, dict) or "JobPosting" not in jsonld._types(ld):
                    continue
                m = _VID_RX.search(str(ld.get("url") or "").strip())
                title = ld.get("title")
                if not m or not isinstance(title, str) or not title.strip():
                    continue
                if _expired(ld.get("validThrough"), now):
                    expired += 1
                    continue
                locs, hints = jsonld.locations(ld)
                org = ld.get("hiringOrganization")
                items.append({
                    "id": m.group(1), "title": _clean(title), "locations": locs, "hints": hints,
                    "posted": ld.get("datePosted") if isinstance(ld.get("datePosted"), str) else None,
                    "type": _employment(ld.get("employmentType")), "remote": jsonld.remote(ld),
                    "org": org.get("name") if isinstance(org, dict) and isinstance(org.get("name"), str) else None,
                    "_desc": jsonld.description(ld)[:20000]})
    company = jsonld.organization_name(page) or (items[0]["org"] if items else None) or title_company(page)
    return total, company, items, expired


def probe(slug, client):
    status, page = client.get_text(LIST.format(slug=slug))
    if status == 200 and "vacancyDataContainer" in (page or ""):
        return status, company_name_of(page)
    st, page = client.get_text(PORTAL.format(slug=slug, page=1))
    if st == 200 and page:
        total, company, _, _ = parse_portal(page)
        if total is not None:
            return 200, company
    return (status if status != 200 else 404), None


def _fetch_portal(slug, client, now=None):
    url = PORTAL.format(slug=slug, page=1)
    status, page = client.get_text(url)
    total, company, items, expired = parse_portal(page, now) if status == 200 and page else (None, None, [], 0)
    if total is None:
        raise FetchError(status if status != 200 else 404, url)
    out, seen, listed, n = Batch(), set(), 0, 1
    while True:
        listed += len(items) + expired
        for it in items:
            if it["id"] not in seen:
                seen.add(it["id"])
                it["company"] = company
                out.append(it)
        if listed >= total or not (items or expired):
            break
        n += 1
        if n > PORTAL_MAX_PAGES:
            break
        st, page = client.get_text(PORTAL.format(slug=slug, page=n))
        if st != 200 or not page:
            break
        t, _, items, expired = parse_portal(page, now)
        if t is None:
            break
    if listed < total:
        out.complete = False  # a page was missing or capped: close nothing
    return out


def fetch(slug, client=None, details=60):
    client = client or default_client()
    url = LIST.format(slug=slug)
    status, page = client.get_text(url)
    if status != 200 or not page or "vacancyDataContainer" not in page:
        return _fetch_portal(slug, client)
    out = Batch(parse_cards(page))
    company = company_name_of(page)
    m = _TOTAL_RX.search(_clean(page[-200000:]))
    total = int(m.group(1)) if m else len(out)
    m = _PORTAL_RX.search(page)
    portal = m.group(1) if m else "external"
    m = _SITE_RX.search(page)
    form = {"typePortal": portal}
    if portal == "microsite" and m:
        form["microSiteId"] = m.group(1)
    del page
    n = 2
    while len(out) < total and n <= MAX_PAGES:
        st, body = client.request(MORE.format(slug=slug, page=n), "POST",
                                  urlencode(dict(form, selectedPage=n)).encode(),
                                  {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                                   "X-Requested-With": "XMLHttpRequest", "Accept": "application/json"})
        try:
            data = json.loads(bytes(body)) if st == 200 and body else None
            more = parse_cards(((data or {}).get("data") or {}).get("htmlContent") or "")
        except (ValueError, AttributeError):
            more = None
        if not more:
            out.complete = False  # could not read every page: close nothing
            break
        seen = {x["id"] for x in out}
        out.extend(x for x in more if x["id"] not in seen)
        n += 1
    if len(out) < total:
        out.complete = False
    for item in out:
        item["company"] = company
    for item in detail_window(out, details, rotate=False):
        st, job_page = client.get_text(JOB.format(slug=slug, id=item["id"]))
        if st == 200 and job_page:
            item["_desc"] = "\n".join(_clean(x) for x in _DESC_RX.findall(job_page))[:20000]
    return out


def normalize(raw, slug, company_name=None):
    url = JOB.format(slug=slug, id=raw.get("id"))
    mod = (raw.get("modality") or "").strip().lower()
    posted = raw.get("posted")  # new template only: a day
    locs = raw.get("locations") or ([raw["location"]] if raw.get("location") else [])
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("title"), company_name=company_name or raw.get("company"),
        department=raw.get("area"), employment_type=raw.get("type"), url=url, apply_url=url,
        posted_at=iso(posted) if posted else None, updated_at=None,
        workplace=raw.get("remote") or WORKPLACE.get(mod), locations=locs,
        country_hints=raw.get("hints") or (), description=raw.get("_desc") or "",
        posted_precision="approx" if posted and is_date_only(posted) else None)
