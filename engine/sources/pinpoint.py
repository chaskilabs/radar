"""Pinpoint public postings feed: https://{slug}.pinpointhq.com/postings.json

Documented by Pinpoint for career sites ("Switch to use the postings.json endpoint", can be fetched
client side, no key): https://developers.pinpointhq.com/docs/jobs-json-endpoint
One request per board: every posting comes with its description, workplace_type and compensation.
robots of {slug}.pinpointhq.com: Disallow /mydata, /admin, /companies only (checked every run).
No posted date in the feed (only deadline_at): posted_precision stays unknown.
"""
from net import default_client, FetchError
from sources.common import build_job, Batch, title_company
from textutil import html_to_text, parse_salary_text

SOURCE = "pinpoint"
FEED = "https://{slug}.pinpointhq.com/postings.json"
HOME = "https://{slug}.pinpointhq.com/"
WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on_site": "onsite", "office": "onsite"}
PERIOD = {"year": "year", "yearly": "year", "annually": "year", "annual": "year", "per_annum": "year",
          "month": "month", "monthly": "month", "hour": "hour", "hourly": "hour"}


def probe(slug, client):
    status, data = client.get_json(FEED.format(slug=slug))
    if status == 200 and not (isinstance(data, dict) and isinstance(data.get("data"), list)):
        return 404, None
    if status != 200:
        return status, None
    st, page = client.get_text(HOME.format(slug=slug))  # board name from <title>: "Jobs at X | X Careers"
    return 200, title_company(page) if st == 200 else None


def fetch(slug, client=None):
    client = client or default_client()
    url = FEED.format(slug=slug)
    status, data = client.get_json(url)
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise FetchError(status if status != 200 else -4, url)
    return Batch(p for p in data["data"] if isinstance(p, dict))


def _salary(raw, text):
    if raw.get("compensation_visible") and raw.get("compensation_minimum") is not None:
        per = PERIOD.get(str(raw.get("compensation_frequency") or "").lower())
        try:
            lo = float(raw["compensation_minimum"])
            hi = float(raw.get("compensation_maximum") or lo)
        except (TypeError, ValueError):
            lo = None
        if per and lo is not None:
            return lo, hi, raw.get("compensation_currency"), per
    return parse_salary_text(text)


def normalize(raw, slug, company_name=None):
    parts = []
    for key, head in (("description", None), ("key_responsibilities", "key_responsibilities_header"),
                      ("skills_knowledge_expertise", "skills_knowledge_expertise_header"),
                      ("benefits", "benefits_header")):
        body = html_to_text(raw.get(key))
        if body:
            h = (raw.get(head) or "").strip() if head else ""
            parts.append((h + "\n" if h else "") + body)
    text = "\n\n".join(parts)
    loc = raw.get("location") or {}
    locs = []
    if isinstance(loc, dict):
        city = ", ".join(x for x in (loc.get("city"), loc.get("province")) if x)
        locs = [x for x in (loc.get("name"), city) if x]
    job = raw.get("job") or {}
    dept = (job.get("department") or {}).get("name") if isinstance(job.get("department"), dict) else None
    url = raw.get("url") or f"https://{slug}.pinpointhq.com{raw.get('path') or ''}"
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("title"), company_name=company_name,
        department=dept, employment_type=raw.get("employment_type_text") or raw.get("employment_type"),
        url=url, apply_url=url, posted_at=None, updated_at=None,
        workplace=WORKPLACE.get(str(raw.get("workplace_type") or "").lower()),
        locations=locs, description=text, salary=_salary(raw, text))
