"""Shared Job builder. Every source returns the same normalized shape.

Descriptions: classification reads the full text (up to textutil.DESC_CAP = 20,000 chars); only
then is the stored copy cut to STORE_DESC_CAP = 4,000 chars (the web shows at most 600)."""
import classify
from display_names import display_name
from policy import apply_policy
from textutil import canonical_url, fix_mojibake, norm_company, norm_title, DESC_CAP

FIELDS = ["id", "source", "company_slug", "company_name", "title", "department", "employment_type",
          "url", "apply_url", "posted_at", "updated_at", "workplace", "location_raw", "description_text",
          "salary_min", "salary_max", "salary_currency", "salary_period", "eligibility_scope",
          "eligibility_countries", "eligibility_regions", "timezones", "evidence", "needs_review",
          "distribution", "source_label", "canonical_url", "dedupe_key", "posted_precision"]
STORE_DESC_CAP = 4000


def build_job(source, slug, job_id, *, title, company_name=None, department=None, employment_type=None,
              url=None, apply_url=None, posted_at=None, updated_at=None, workplace=None, locations=(),
              description="", salary=None, country_hints=(), anchor_only=False, location_raw=None, posted_precision=None):
    """Classify and assemble a Job dict. `salary` is (min, max, currency, period) or None.
    posted_precision: exact (timestamp), approx (day only or relative), unknown (no date).
    Default: exact when posted_at is set, unknown otherwise."""
    # Repair UTF-8 that some upstream step decoded as cp1252/latin-1; a re-crawl overwrites the row.
    locations = [fix_mojibake(str(l).strip()) for l in locations if l and str(l).strip()]
    locations = list(dict.fromkeys(locations))
    description = fix_mojibake(description or "")[:DESC_CAP]
    title = fix_mojibake((title or "").strip())
    company_name = display_name(source, slug, fix_mojibake(company_name))  # never a bare slug/tenant
    department = fix_mojibake(department)
    location_raw = fix_mojibake(location_raw)
    c = classify.classify(workplace=workplace, locations=locations, title=title, description=description,
                          country_hints=country_hints, anchor_only=anchor_only)
    smin = smax = scur = sper = None
    if salary and salary[3] in ("year", "month", "hour"):
        smin, smax, scur, sper = salary
    scope_key = "global" if c["eligibility_scope"] == "global" else \
        ",".join(c["eligibility_countries"] + c["eligibility_regions"]) or "unknown"
    job = {
        "id": f"{source}:{slug}:{job_id}", "source": source, "company_slug": slug,
        "company_name": company_name, "title": title, "department": department,
        "employment_type": employment_type, "url": url, "apply_url": apply_url or url,
        "posted_at": posted_at, "updated_at": updated_at, "workplace": c["workplace"],
        "location_raw": location_raw or " | ".join(locations) or None,
        "description_text": description[:STORE_DESC_CAP],  # cut AFTER classify read the full text
        "salary_min": smin, "salary_max": smax, "salary_currency": scur, "salary_period": sper,
        "eligibility_scope": c["eligibility_scope"], "eligibility_countries": c["eligibility_countries"],
        "eligibility_regions": c["eligibility_regions"], "timezones": c["timezones"],
        "evidence": c["evidence"], "needs_review": c["needs_review"],
        "canonical_url": canonical_url(url),
        "posted_precision": (posted_precision or "exact") if posted_at else "unknown",
        "dedupe_key": f"{norm_company(company_name)}|{norm_title(title)}|{scope_key}",
    }
    return apply_policy(job)


class Batch(list):
    """Raw postings of one board. complete=False means the fetch was capped (page limit, detail
    budget does not count), so crawl must not close jobs that are missing from it."""
    complete = True
    note = ""


def detail_window(items, details, now=None, rotate=True):
    """The items whose detail page is fetched this run: `details` of them, starting at an offset that
    moves every hour, so over successive runs every listing of a big board gets its detail once.
    (A listing-only upsert never wipes a description stored earlier: db.DETAIL_COLS.)
    rotate=False for link_only sources: they store no description, so a listing-only upsert would
    replace eligibility read from a detail with the weaker listing-only one. A fixed window (the first
    `details`) keeps every job's classification stable from run to run."""
    import time
    n = len(items)
    if not n or not details or details <= 0:
        return []
    if details >= n:
        return list(items)
    if not rotate:
        return list(items[:details])
    start = (int((now if now is not None else time.time()) // 3600) * details) % n
    return [items[(start + i) % n] for i in range(details)]


_TITLE_RX = None


def title_company(page):
    """Company name from a career page <title> ("Jobs at Acme | Acme Careers", "Acme - Careers"),
    or None. The page is untrusted: one fixed regex, the result is cut to 120 chars."""
    import html as _html
    import re
    global _TITLE_RX
    if _TITLE_RX is None:
        _TITLE_RX = re.compile(r"<title[^>]*>\s*(.*?)\s*</title>", re.S | re.I)
    m = _TITLE_RX.search((page or "")[:200000])
    if not m:
        return None
    t = " ".join(_html.unescape(m.group(1)).split())
    t = re.split(r"\s+[|–-]\s+", t)[0]
    t = re.sub(r"^(?:jobs|careers|current openings|open positions|vacantes|vagas)\s+(?:at|en|em|na|no)\s+", "", t, flags=re.I)
    t = re.sub(r"\s+(?:jobs|careers|career site|career page|empleos|vagas)$", "", t, flags=re.I).strip()
    if not t or t.lower() in ("jobs", "careers", "home", "404", "not found"):
        return None
    return t[:120]


def safe_xml(body):
    """Parse untrusted XML with the stdlib only. Feeds never need a DTD, so any DOCTYPE or ENTITY
    declaration (XXE, billion laughs) is refused before expat sees it."""
    import xml.etree.ElementTree as ET
    if isinstance(body, str):
        body = body.encode("utf-8")
    if b"<!DOCTYPE" in body[:4096].upper() or b"<!ENTITY" in body.upper():
        raise ET.ParseError("DTD/ENTITY declarations are not accepted")
    return ET.fromstring(body)
