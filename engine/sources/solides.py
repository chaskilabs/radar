"""Solides (Brazil): company career pages {slug}.vagas.solides.com.br.

The career page itself (a Next.js site) loads its openings from
  GET https://apigw.solides.com.br/jobs/v3/companies/{slug}/vacancies?take=25&page=N
(take is capped at 25 by the API). Every vacancy comes with its full description, city/state/country,
homeOffice and jobType (presencial / remoto / hibrido), createdAt (a day) and contract type (CLT, PJ).
Public job page: https://{slug}.vagas.solides.com.br/vaga/{id} (schema.org JobPosting).

robots: {slug}.vagas.solides.com.br/robots.txt is 404 and apigw.solides.com.br/robots.txt answers 403,
so neither restricts us (RFC 9309: 4xx = no restriction); vagas.solides.com.br allows * on /.
Terms (solides.com.br/termos-de-uso) are a contract with paying client companies; no clause on
automated reading of public vacancies. The client checks robots on every run anyway.
probe(): an unknown company still answers 200 on the API (count 0) and on the career page, so the
probe reads the career page and requires pageProps.company.slug == slug.
"""
import json
import re

from net import default_client, FetchError
from sources.common import build_job, Batch
from textutil import html_to_text, iso, parse_salary_text

SOURCE = "solides"
HOME = "https://{slug}.vagas.solides.com.br/"
API = "https://apigw.solides.com.br/jobs/v3/companies/{slug}/vacancies?take=25&page={page}"
JOB = "https://{slug}.vagas.solides.com.br/vaga/{id}"
MAX_PAGES = 40  # 1000 vacancies; past that the batch is partial
WORKPLACE = {"presencial": "onsite", "remoto": "remote", "home_office": "remote", "homeoffice": "remote",
             "hibrido": "hybrid", "híbrido": "hybrid"}
_NEXT_RX = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def company_from_page(page):
    """pageProps.company of the career page, or None."""
    m = _NEXT_RX.search(page or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    comp = ((data.get("props") or {}).get("pageProps") or {}).get("company")
    return comp if isinstance(comp, dict) else None


def probe(slug, client):
    status, page = client.get_text(HOME.format(slug=slug))
    if status != 200:
        return status, None
    comp = company_from_page(page)
    if not comp or str(comp.get("slug") or "").lower() != slug.lower():
        return 404, None
    return 200, (comp.get("name") or "").strip()[:120] or None


def fetch(slug, client=None, max_pages=MAX_PAGES):
    client = client or default_client()
    out, page, total_pages = Batch(), 1, None
    while True:
        url = API.format(slug=slug, page=page)
        status, data = client.get_json(url)
        if status != 200 or not isinstance(data, dict):
            if not out:
                raise FetchError(status if status != 200 else -4, url)
            out.complete = False  # a later page failed: close nothing
            break
        if total_pages is None:
            total_pages = int(data.get("totalPages") or 0)
        rows = [r for r in data.get("data") or [] if isinstance(r, dict)]
        out.extend(r for r in rows if not r.get("isHiddenJob") and not r.get("isDisabled"))
        if not rows or page >= total_pages:
            break
        if page >= max_pages:
            out.complete = False
            break
        page += 1
    return out


def _names(xs):
    return [x.get("name") for x in xs or [] if isinstance(x, dict) and x.get("name")]


def normalize(raw, slug, company_name=None):
    addr = raw.get("address") if isinstance(raw.get("address"), dict) else {}
    city = (raw.get("city") or addr.get("city") or {})
    state = (raw.get("state") or addr.get("state") or {})
    country = addr.get("country") if isinstance(addr.get("country"), dict) else {}
    parts = [city.get("name") if isinstance(city, dict) else None,
             state.get("code") if isinstance(state, dict) else None,
             country.get("name") or ("Brasil" if city or state else None)]
    loc = ", ".join(p for p in parts if p)
    hint = (country.get("code") or ("BR" if city or state else "")).upper()
    jt = str(raw.get("jobType") or "").lower()
    workplace = "remote" if raw.get("homeOffice") is True else WORKPLACE.get(jt)
    text = html_to_text(raw.get("description"))
    created = raw.get("createdAt")
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("title"),
        company_name=company_name or (raw.get("companyName") or "").strip() or None,
        department=", ".join(_names(raw.get("occupationAreas"))) or None,
        employment_type=", ".join(_names(raw.get("recruitmentContractType"))) or None,
        url=JOB.format(slug=slug, id=raw.get("id")), posted_at=iso(created), updated_at=None,
        workplace=workplace, locations=[loc] if loc else [], description=text,
        salary=parse_salary_text(text), country_hints=[hint] if len(hint) == 2 else [],
        posted_precision="approx")
