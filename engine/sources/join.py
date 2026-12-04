"""JOIN (join.com) company career pages. No slug guessing: companies come from JOIN's public
sitemap https://join.com/companies/sitemap.xml (declared in join.com/robots.txt).

There is no public read API (JOIN's API is for employers). The company page embeds its job list
as JSON in <script id="island-page-data">; each job page embeds the full job (and a JobPosting
JSON-LD). robots: only /*/lp/ is disallowed. The job contact person's name is never stored.
"""
import json
import re

from net import default_client, FetchError
from sources.common import build_job, Batch
from sources.sitemap import iter_sitemap
from textutil import html_to_text, iso, parse_salary_text

SOURCE = "join"
SITEMAP = "https://join.com/companies/sitemap.xml"
COMPANY = "https://join.com/companies/{slug}"
_DATA_RX = re.compile(r'<script[^>]*id="island-page-data"[^>]*>(.*?)</script>', re.S)
_NEXT_RX = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_SLUG_RX = re.compile(r"^https://join\.com/companies/([A-Za-z0-9_.-]+)/?$")
WORKPLACE = {"REMOTE": "remote", "HYBRID": "hybrid", "ONSITE": "onsite", "ON_SITE": "onsite"}
SAL_PERIOD = {"PER_YEAR": "year", "PER_MONTH": "month", "PER_HOUR": "hour"}


def companies_from_sitemap(client, limit=100, skip=0):
    out = []
    for loc, _ in iter_sitemap(client, SITEMAP):
        m = _SLUG_RX.match(loc)
        if not m:
            continue
        if skip:
            skip -= 1
            continue
        out.append(m.group(1))
        if len(out) >= limit:
            break
    return out


def page_data(page):
    """pageData from <script id="island-page-data"> or, on older pages, from __NEXT_DATA__."""
    m = _DATA_RX.search(page or "")
    nxt = None if m else _NEXT_RX.search(page or "")
    if not (m or nxt):
        return None
    try:
        d = json.loads((m or nxt).group(1)) or {}
    except ValueError:
        return None
    if nxt:
        d = (d.get("props") or {}).get("pageProps") or {}
    return d.get("pageData") or None


def probe(slug, client):
    status, page = client.get_text(COMPANY.format(slug=slug))
    if status == 200 and page_data(page) is None:
        return 404, None
    return status, None


def fetch(slug, client=None, details=10, max_pages=20):
    client = client or default_client()
    out, page_no = Batch(), 1
    while True:
        url = COMPANY.format(slug=slug) + (f"?page={page_no}" if page_no > 1 else "")
        status, page = client.get_text(url)
        pd = page_data(page) if status == 200 else None
        if pd is None:
            if page_no == 1:
                raise FetchError(status if status != 200 else -4, url)
            out.complete = False
            break
        company = (pd.get("company") or {}).get("name")
        jobs = pd.get("jobs") or {}
        for it in jobs.get("items") or []:
            it["_company"] = company
            out.append(it)
        pages = (jobs.get("pagination") or {}).get("pageCount") or 1
        if page_no >= pages or not jobs.get("items"):
            break
        if page_no >= max_pages:
            out.complete = False
            break
        page_no += 1
    seen_ids = set()
    for it in out:  # a job listed on two pages must count once
        it["_dup"] = it.get("id") in seen_ids
        seen_ids.add(it.get("id"))
    out[:] = [it for it in out if not it.pop("_dup")]
    for it in out[:details]:
        st, page = client.get_text(COMPANY.format(slug=slug) + "/" + str(it.get("idParam")))
        pd = page_data(page) if st == 200 else None
        if pd and isinstance(pd.get("job"), dict):
            job = pd["job"]
            it["_detail"] = {k: job.get(k) for k in (
                "description", "updatedAt", "salaryFrequency", "salaryAmountFrom", "salaryAmountTo",
                "remoteRegion", "remoteType", "office", "contractType", "employmentType", "category")}
    return out


def _salary(d, text):
    per = SAL_PERIOD.get(d.get("salaryFrequency") or "")
    lo = (d.get("salaryAmountFrom") or {}).get("amount")
    hi = (d.get("salaryAmountTo") or {}).get("amount")
    cur = (d.get("salaryAmountFrom") or d.get("salaryAmountTo") or {}).get("currency")
    if per and lo is not None:
        return lo / 100.0, (hi if hi is not None else lo) / 100.0, cur, per  # JOIN sends cents
    return parse_salary_text(text)


def _region_name(r):
    if isinstance(r, dict):
        return r.get("name") or r.get("label") or r.get("type")
    return r if isinstance(r, str) else None


def normalize(raw, slug, company_name=None):
    d = raw.get("_detail") or {}
    city = raw.get("city") or {}
    loc = ", ".join(x for x in (city.get("cityName"), city.get("countryName")) if x)
    locs = [loc] if loc else []
    region = _region_name(d.get("remoteRegion"))
    if region:
        locs.append(region)
    cc = (raw.get("country") or {}).get("iso3166")
    text = html_to_text(d.get("description"))
    url = COMPANY.format(slug=slug) + "/" + str(raw.get("idParam"))
    emp = (d.get("employmentType") or raw.get("employmentType") or {}).get("name")
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("title"),
        company_name=company_name or raw.get("_company"),
        department=(raw.get("category") or {}).get("name"), employment_type=emp,
        url=url, apply_url=url, posted_at=iso(raw.get("createdAt")), updated_at=iso(d.get("updatedAt")),
        workplace=WORKPLACE.get(raw.get("workplaceType") or ""), locations=locs, description=text,
        salary=_salary(d, text), country_hints=[cc] if cc else [])
