"""Personio public XML feed: https://{slug}.jobs.personio.de/xml (documented by Personio).

slug is the subdomain, or a full host when it contains a dot (e.g. "acme.jobs.personio.com").
No remote field: workplace is inferred from office names, title and description.
"""
import xml.etree.ElementTree as ET

from net import default_client, FetchError
from sources.common import build_job, Batch, safe_xml
from textutil import html_to_text, iso, parse_salary_text

SOURCE = "personio"
SAL_PERIOD = {"yearly": "year", "monthly": "month", "hourly": "hour", "year": "year", "month": "month",
              "hour": "hour"}


def host(slug):
    return slug if "." in slug else f"{slug}.jobs.personio.de"


def feed_url(slug):
    return f"https://{host(slug)}/xml?language=en"


def probe(slug, client):
    status, body = client.request(feed_url(slug), headers={"Accept": "application/xml, text/xml"})
    if status == 200 and body and b"<workzag-jobs" not in body[:2000]:
        return 404, None  # an HTML landing page is not a feed
    return status, None


def _txt(el, tag):
    x = el.find(tag)
    return (x.text or "").strip() if x is not None and x.text else None


def parse_feed(body):
    """Bytes of the XML feed -> list of plain dicts (one per <position>)."""
    out = Batch()
    root = safe_xml(body)
    for p in root.iter("position"):
        d = {k: _txt(p, k) for k in ("id", "subcompany", "office", "department", "recruitingCategory",
                                      "name", "employmentType", "seniority", "schedule", "createdAt",
                                      "occupationCategory", "keywords")}
        d["additionalOffices"] = [o.text.strip() for o in p.findall("additionalOffices/office") if o.text]
        d["jobDescriptions"] = [(_txt(j, "name") or "", _txt(j, "value") or "")
                                for j in p.findall("jobDescriptions/jobDescription")]
        s = p.find("salaryInformation")
        if s is not None:
            d["salary"] = {k: _txt(s, k) for k in ("min", "max", "currencyCode", "type")}
        out.append(d)
    return out


def fetch(slug, client=None):
    client = client or default_client()
    url = feed_url(slug)
    status, body = client.request(url, headers={"Accept": "application/xml, text/xml"})
    if status != 200 or not body:
        raise FetchError(status, url)
    try:
        return parse_feed(body)
    except ET.ParseError:
        raise FetchError(-4, url)


def _salary(d, text):
    s = d.get("salary") or {}
    per = SAL_PERIOD.get((s.get("type") or "").lower())
    try:
        lo = float(s["min"]) if s.get("min") else None
        hi = float(s["max"]) if s.get("max") else lo
    except ValueError:
        lo = hi = None
    if per and lo is not None:
        return lo, hi, s.get("currencyCode"), per
    return parse_salary_text(text)


def normalize(raw, slug, company_name=None):
    parts = []
    for name, value in raw.get("jobDescriptions") or []:
        body = html_to_text(value)
        if body:
            parts.append((name + "\n" if name else "") + body)
    text = "\n\n".join(parts)
    locs = [raw.get("office")] + list(raw.get("additionalOffices") or [])
    url = f"https://{host(slug)}/job/{raw.get('id')}"
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("name"),
        company_name=company_name or raw.get("subcompany"),
        department=raw.get("department"), employment_type=raw.get("employmentType"),
        url=url, apply_url=url, posted_at=iso(raw.get("createdAt")), updated_at=None,
        workplace=None, locations=locs, description=text, salary=_salary(raw, text))
