"""HiringRoom (Argentina, LATAM): company career sites https://{slug}.hiringroom.com/jobs

No JSON feed and no JSON-LD. The listing page is server-rendered HTML (20 vacancies per page, each a
card: /jobs/get_vacancy/{id}, title, location, area, tags such as Full-time / Remoto / Hibrido);
further pages come from the same POST the page itself makes (/jobs/getVacanciesForPortal/{n} with
typePortal from the page and selectedPage=n, JSON
with the cards in data.htmlContent). Detail page /jobs/get_vacancy/{id}: description
(div.job-description-content). No posted date anywhere: posted_precision stays unknown.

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
from sources.common import build_job, Batch, detail_window, title_company

SOURCE = "hiringroom"
LIST = "https://{slug}.hiringroom.com/jobs"
MORE = "https://{slug}.hiringroom.com/jobs/getVacanciesForPortal/{page}"
JOB = "https://{slug}.hiringroom.com/jobs/get_vacancy/{id}"
MAX_PAGES = 25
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


def probe(slug, client):
    status, page = client.get_text(LIST.format(slug=slug))
    if status == 200 and "vacancyDataContainer" not in (page or ""):
        return 404, None
    return status, company_name_of(page) if status == 200 else None


def fetch(slug, client=None, details=60):
    client = client or default_client()
    url = LIST.format(slug=slug)
    status, page = client.get_text(url)
    if status != 200 or not page or "vacancyDataContainer" not in page:
        raise FetchError(status if status != 200 else 404, url)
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
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("title"), company_name=company_name or raw.get("company"),
        department=raw.get("area"), employment_type=raw.get("type"), url=url, apply_url=url,
        posted_at=None, updated_at=None, workplace=WORKPLACE.get(mod),
        locations=[raw["location"]] if raw.get("location") else [], description=raw.get("_desc") or "")
