"""Ashby public job board API. Uses workplaceType, never isRemote (wrong 68% of the time).
The posting API has no company name; probe() reads it from the hosted board page
(jobs.ashbyhq.com/{slug}: "organization":{..."name":"OpenAI"}, or <title>OpenAI Jobs</title>)."""
import html
import json
import re

from net import default_client, FetchError
from sources.common import build_job
from textutil import clean_text, html_to_text, iso, parse_salary_text, INTERVAL_MAP

SOURCE = "ashby"
BOARD = "https://api.ashbyhq.com/posting-api/job-board/{slug}"
WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite"}


HOSTED = "https://jobs.ashbyhq.com/{slug}"
_ORG_RX = re.compile(r'"organization"\s*:\s*\{"organizationId"\s*:\s*"[^"]*"\s*,\s*"name"\s*:\s*("(?:[^"\\]|\\.){1,200}")')
_TITLE_RX = re.compile(r"<title[^>]*>\s*(.*?)\s*</title>", re.S | re.I)


def org_name(page):
    """Company name from the hosted board page, or None. Page text is data: only a fixed regex."""
    m = _ORG_RX.search(page or "")
    if m:
        try:
            name = json.loads(m.group(1)).strip()
        except ValueError:
            name = ""
        if name:
            return name[:120]
    m = _TITLE_RX.search((page or "")[:20000])
    if m:
        t = re.sub(r"\s+Jobs$", "", html.unescape(m.group(1)).strip())
        if t and t.lower() not in ("jobs", "ashby"):
            return t[:120]
    return None


def board_name(slug, client):
    status, page = client.get_text(HOSTED.format(slug=slug))
    return org_name(page) if status == 200 else None


def probe(slug, client):
    status, data = client.get_json(BOARD.format(slug=slug))
    del data
    return status, board_name(slug, client) if status == 200 else None


def fetch(slug, client=None):
    client = client or default_client()
    url = BOARD.format(slug=slug) + "?includeCompensation=true"
    status, data = client.get_json(url)
    if status != 200 or data is None:
        raise FetchError(status, url)
    return [j for j in data.get("jobs", []) if j.get("isListed", True)]


def _salary(raw, text):
    comp = raw.get("compensation") or {}
    for c in comp.get("summaryComponents") or []:
        if c.get("compensationType") == "Salary" and c.get("minValue") is not None:
            per = INTERVAL_MAP.get(c.get("interval"))
            if per:
                return (c.get("minValue"), c.get("maxValue") or c.get("minValue"), c.get("currencyCode"), per)
    return parse_salary_text(text)


def normalize(raw, slug, company_name=None):
    locs = [raw.get("location")] + [s.get("location") for s in raw.get("secondaryLocations") or []]
    text = clean_text(raw.get("descriptionPlain")) or html_to_text(raw.get("descriptionHtml"))
    country = ((raw.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
    if country and not any(locs):
        locs.append(country)
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("title"), company_name=company_name,
        department=raw.get("department") or raw.get("team"), employment_type=raw.get("employmentType"),
        url=raw.get("jobUrl"), apply_url=raw.get("applyUrl"), posted_at=iso(raw.get("publishedAt")),
        updated_at=iso(raw.get("updatedAt") or raw.get("publishedAt")),
        workplace=WORKPLACE.get((raw.get("workplaceType") or "").lower()),
        locations=locs, description=text, salary=_salary(raw, text))
