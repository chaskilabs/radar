"""Lever postings API (v0). Paginated with skip/limit to keep memory low.
The API has no company name; probe() reads the <title> of the hosted board (jobs.lever.co/{slug})."""
import html
import re

from net import default_client, FetchError
from sources.common import build_job
from textutil import clean_text, html_to_text, iso, parse_salary_text, INTERVAL_MAP

SOURCE = "lever"
BASE = "https://api.lever.co/v0/postings/{slug}?mode=json"
PAGE = 100
WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite"}


HOSTED = "https://jobs.lever.co/{slug}"
_TITLE_RX = re.compile(r"<title[^>]*>\s*(.*?)\s*</title>", re.S | re.I)


def org_name(page):
    m = _TITLE_RX.search((page or "")[:20000])
    t = html.unescape(m.group(1)).strip() if m else ""
    return t[:120] if t and t.lower() not in ("lever", "jobs") else None


def board_name(slug, client):
    status, page = client.get_text(HOSTED.format(slug=slug))
    return org_name(page) if status == 200 else None


def probe(slug, client):
    status, data = client.get_json(BASE.format(slug=slug) + "&limit=1")
    return status, board_name(slug, client) if status == 200 else None


def fetch(slug, client=None, max_pages=50):
    client = client or default_client()
    out, skip = [], 0
    for _ in range(max_pages):
        url = BASE.format(slug=slug) + f"&skip={skip}&limit={PAGE}"
        status, data = client.get_json(url)
        if status != 200 or not isinstance(data, list):
            raise FetchError(status, url)
        out.extend(data)
        if len(data) < PAGE:
            break
        skip += PAGE
    return out


def _text(raw):
    parts = [clean_text(raw.get("descriptionPlain")) or html_to_text(raw.get("description"))]
    for li in raw.get("lists") or []:
        parts.append((li.get("text") or "") + "\n" + html_to_text(li.get("content")))
    parts.append(clean_text(raw.get("additionalPlain")) or html_to_text(raw.get("additional")))
    return clean_text("\n\n".join(p for p in parts if p))


def _salary(raw, text):
    s = raw.get("salaryRange") or {}
    per = INTERVAL_MAP.get(s.get("interval"))
    if s.get("min") is not None and per:
        return (s.get("min"), s.get("max") or s.get("min"), s.get("currency"), per)
    return parse_salary_text(raw.get("salaryDescriptionPlain") or "") or parse_salary_text(text)


def normalize(raw, slug, company_name=None):
    cat = raw.get("categories") or {}
    locs = [cat.get("location")] + list(cat.get("allLocations") or [])
    text = _text(raw)
    country = raw.get("country")
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("text"), company_name=company_name,
        department=cat.get("team") or cat.get("department"), employment_type=cat.get("commitment"),
        url=raw.get("hostedUrl"), apply_url=raw.get("applyUrl"), posted_at=iso(raw.get("createdAt")),
        updated_at=iso(raw.get("updatedAt") or raw.get("createdAt")),
        workplace=WORKPLACE.get((raw.get("workplaceType") or "").lower()), locations=locs,
        description=text, salary=_salary(raw, text), country_hints=[country] if country else [])
