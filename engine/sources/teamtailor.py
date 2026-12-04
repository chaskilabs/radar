"""Teamtailor career site RSS: https://{slug}.teamtailor.com/jobs.rss (or a custom host).

robots sends Content-Signal "search=yes, ai-train=no, ai-input=yes": we index and show the jobs,
and never use this data to train models (policy.SOURCE_POLICY["teamtailor"]["ai_train"] = "no").
remoteStatus: none (onsite), hybrid, fully (remote), temporary (inferred from text).
"""
import re
import xml.etree.ElementTree as ET

from net import default_client, FetchError
from sources.common import build_job, Batch, safe_xml
from textutil import html_to_text, iso, parse_salary_text

SOURCE = "teamtailor"
TT = "{https://teamtailor.com/locations}"
WORKPLACE = {"none": "onsite", "hybrid": "hybrid", "fully": "remote", "remote": "remote"}
_ID_RX = re.compile(r"/jobs/(\d+)")


def host(slug):
    return slug if "." in slug else f"{slug}.teamtailor.com"


def feed_url(slug):
    return f"https://{host(slug)}/jobs.rss"


def probe(slug, client):
    status, body = client.request(feed_url(slug), headers={"Accept": "application/rss+xml, application/xml"})
    if status == 200 and body and b"<rss" not in body[:500]:
        return 404, None
    return status, None


def parse_feed(body):
    root = safe_xml(body)
    ch = root.find("channel")
    company = (ch.findtext("title") or "").strip() if ch is not None else ""
    out = Batch()
    for it in root.iter("item"):
        locs = []
        for loc in it.iter(TT + "location"):
            city = (loc.findtext(TT + "city") or loc.findtext(TT + "name") or "").strip()
            country = (loc.findtext(TT + "country") or "").strip()
            name = ", ".join(x for x in (city, country) if x)
            if name:
                locs.append(name)
        out.append({
            "title": (it.findtext("title") or "").strip(),
            "description": it.findtext("description") or "",
            "pubDate": (it.findtext("pubDate") or "").strip(),
            "link": (it.findtext("link") or "").strip(),
            "guid": (it.findtext("guid") or "").strip(),
            "remoteStatus": (it.findtext("remoteStatus") or "").strip().lower(),
            "department": (it.findtext(TT + "department") or "").strip() or None,
            "locations": locs, "company": company,
        })
    return out


def fetch(slug, client=None):
    client = client or default_client()
    url = feed_url(slug)
    status, body = client.request(url, headers={"Accept": "application/rss+xml, application/xml"})
    if status != 200 or not body:
        raise FetchError(status, url)
    try:
        return parse_feed(body)
    except ET.ParseError:
        raise FetchError(-4, url)


def normalize(raw, slug, company_name=None):
    text = html_to_text(raw.get("description"))
    m = _ID_RX.search(raw.get("link") or "")
    job_id = m.group(1) if m else raw.get("guid")
    return build_job(
        SOURCE, slug, job_id, title=raw.get("title"), company_name=company_name or raw.get("company"),
        department=raw.get("department"), url=raw.get("link"), apply_url=raw.get("link"),
        posted_at=iso(raw.get("pubDate")), updated_at=None,
        workplace=WORKPLACE.get(raw.get("remoteStatus") or ""), locations=raw.get("locations") or [],
        description=text, salary=parse_salary_text(text))
