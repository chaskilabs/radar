"""Workable careers API (v3 list via POST, v2 detail via GET). Undocumented: may change.

The list has no description. Details cost one request each, so fetch() pulls at most
`details` of them (default 25 per board). The listed country is often only an anchor
(locations[].hidden = true): the real region is in the title or the description.
"""
from net import default_client, FetchError
from sources.common import build_job
from textutil import html_to_text, iso, parse_salary_text

SOURCE = "workable"
LIST = "https://apply.workable.com/api/v3/accounts/{slug}/jobs"
DETAIL = "https://apply.workable.com/api/v2/accounts/{slug}/jobs/{code}"
WIDGET = "https://apply.workable.com/api/v1/widget/accounts/{slug}"
WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "on_site": "onsite", "onsite": "onsite"}


def probe(slug, client):
    status, data = client.get_json(WIDGET.format(slug=slug))
    return status, (data or {}).get("name") if status == 200 else None


def fetch(slug, client=None, details=25, max_pages=20):
    client = client or default_client()
    out, token = [], None
    body = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
    for _ in range(max_pages):
        if token:
            body["token"] = token
        url = LIST.format(slug=slug)
        status, data = client.post_json(url, body)
        if status != 200 or data is None:
            raise FetchError(status, url)
        out.extend(data.get("results") or [])
        token = data.get("nextPage")
        if not token:
            break
    for j in out[:details]:
        status, d = client.get_json(DETAIL.format(slug=slug, code=j.get("shortcode")))
        if status == 200 and d:
            for k in ("description", "requirements", "benefits"):
                j[k] = d.get(k)
    return out


def normalize(raw, slug, company_name=None):
    locs, hints, raw_names, all_hidden = [], [], [], True
    for l in raw.get("locations") or [raw.get("location") or {}]:
        name = ", ".join(x for x in [l.get("city"), l.get("region"), l.get("country")] if x)
        if name:
            raw_names.append(name)
        if l.get("countryCode"):
            hints.append(l["countryCode"])
        if not l.get("hidden"):
            all_hidden = False
            if name:
                locs.append(name)
    text = "\n\n".join(html_to_text(raw.get(k)) for k in ("description", "requirements", "benefits") if raw.get(k))
    deps = raw.get("department") or []
    dep = ", ".join(deps) if isinstance(deps, list) else deps
    url = f"https://apply.workable.com/{slug}/j/{raw.get('shortcode')}/"
    return build_job(
        SOURCE, slug, raw.get("shortcode") or raw.get("id"), title=raw.get("title"),
        company_name=company_name, department=dep or None, employment_type=raw.get("type"),
        url=url, apply_url=url + "apply/", posted_at=iso(raw.get("published")),
        updated_at=iso(raw.get("published")), workplace=WORKPLACE.get((raw.get("workplace") or "").lower()),
        locations=locs, description=text, salary=parse_salary_text(text),
        country_hints=hints, anchor_only=all_hidden,
        location_raw=" | ".join(raw_names) or None)
