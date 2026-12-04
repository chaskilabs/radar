"""Recruitee public offers API: https://{slug}.recruitee.com/api/offers/

Each offer has remote / hybrid / on_site booleans, locations[] with ISO-2 country codes, salary.
"""
from net import default_client, FetchError
from sources.common import build_job, Batch
from textutil import html_to_text, iso, parse_salary_text

SOURCE = "recruitee"
BASE = "https://{slug}.recruitee.com/api/offers/"
SAL_PERIOD = {"year": "year", "yearly": "year", "annually": "year", "per_year": "year", "month": "month",
              "monthly": "month", "per_month": "month", "hour": "hour", "hourly": "hour", "per_hour": "hour"}


def probe(slug, client):
    status, data = client.get_json(BASE.format(slug=slug))
    if status == 200 and not isinstance(data, dict):
        return 404, None
    return status, None


def fetch(slug, client=None):
    client = client or default_client()
    url = BASE.format(slug=slug)
    status, data = client.get_json(url)
    if status != 200 or not isinstance(data, dict):
        raise FetchError(status, url)
    return Batch(o for o in data.get("offers") or [] if (o.get("status") or "published") == "published")


def _workplace(raw):
    if raw.get("remote"):
        return "remote"
    if raw.get("hybrid"):
        return "hybrid"
    if raw.get("on_site"):
        return "onsite"
    return None


def _salary(raw, text):
    s = raw.get("salary") or {}
    per = SAL_PERIOD.get(str(s.get("period") or "").lower())
    try:
        lo = float(s["min"]) if s.get("min") not in (None, "") else None
        hi = float(s["max"]) if s.get("max") not in (None, "") else lo
    except (TypeError, ValueError):
        lo = hi = None
    if per and lo is not None:
        return lo, hi, s.get("currency"), per
    return parse_salary_text(text)


def normalize(raw, slug, company_name=None):
    locs, hints = [], []
    for l in raw.get("locations") or []:
        name = ", ".join(x for x in (l.get("city"), l.get("state"), l.get("country")) if x) or l.get("name")
        if name:
            locs.append(name)
        if l.get("country_code"):
            hints.append(l["country_code"])
    if not locs and raw.get("location"):
        locs.append(raw["location"])
    if raw.get("country_code") and raw["country_code"] not in hints:
        hints.append(raw["country_code"])
    text = "\n\n".join(html_to_text(raw.get(k)) for k in ("description", "requirements") if raw.get(k))
    url = raw.get("careers_url") or f"https://{slug}.recruitee.com/o/{raw.get('slug')}"
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("title"),
        company_name=company_name or raw.get("company_name"), department=raw.get("department"),
        employment_type=raw.get("employment_type_code"), url=url,
        apply_url=raw.get("careers_apply_url") or url,
        posted_at=iso(raw.get("published_at") or raw.get("created_at")), updated_at=iso(raw.get("updated_at")),
        workplace=_workplace(raw), locations=locs, description=text, salary=_salary(raw, text),
        country_hints=hints)
