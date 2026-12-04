"""Greenhouse job board API (boards-api). No remote flag: workplace is inferred from text."""
from net import default_client, FetchError
from sources.common import build_job
from textutil import html_to_text, iso, parse_salary_text

SOURCE = "greenhouse"
BOARD = "https://boards-api.greenhouse.io/v1/boards/{slug}"


def probe(slug, client):
    status, data = client.get_json(BOARD.format(slug=slug))
    return status, (data or {}).get("name") if status == 200 else None


def fetch(slug, client=None):
    client = client or default_client()
    url = BOARD.format(slug=slug) + "/jobs?content=true"
    status, data = client.get_json(url)
    if status != 200 or data is None:
        raise FetchError(status, url)
    return data.get("jobs", [])


def normalize(raw, slug, company_name=None):
    text = html_to_text(raw.get("content"))
    locs = [(raw.get("location") or {}).get("name")]
    for o in raw.get("offices") or []:
        if o.get("location") and o.get("location") not in locs:
            locs.append(o.get("location"))
    deps = [d.get("name") for d in raw.get("departments") or [] if d.get("name")]
    emp = None
    for m in raw.get("metadata") or []:
        if (m.get("name") or "").lower() in ("employment type", "employment_type", "job type") and m.get("value"):
            emp = m.get("value") if isinstance(m.get("value"), str) else None
    return build_job(
        SOURCE, slug, raw.get("id"), title=raw.get("title"),
        company_name=company_name or raw.get("company_name"), department=", ".join(deps) or None,
        employment_type=emp, url=raw.get("absolute_url"), apply_url=raw.get("absolute_url"),
        posted_at=iso(raw.get("first_published")), updated_at=iso(raw.get("updated_at")),
        workplace=None, locations=locs, description=text, salary=parse_salary_text(text))
