"""BambooHR career sites: https://{slug}.bamboohr.com/careers

The career page loads its openings from two JSON endpoints of the same host (no login):
  list:   GET https://{slug}.bamboohr.com/careers/list         every open job (title, city/state,
          atsLocation country, isRemote, locationType, department, employment status)
  detail: GET https://{slug}.bamboohr.com/careers/{id}/detail  description, datePosted (a day),
          addressCountry, compensation (free text)
Details cost one request each, so fetch() reads at most `details` (60) per run, always the first ones
(link_only: a fixed window keeps classification stable). robots of the tenant: "User-Agent: * / Disallow:" (everything allowed), checked every run.
An unknown tenant redirects to www.bamboohr.com (HTML): probe() answers 404 when the body is not JSON.

Distribution is link_only (policy.py): BambooHR's terms of service (bamboohr.com/legal/terms-of-service
section 4.2) bind its customers not to "monitor or copy any content from the Service" with a robot.
We are not a customer, but we keep only title, location, eligibility and the link, never the text.
"""
from net import default_client, FetchError
from sources.common import build_job, Batch, detail_window
from textutil import html_to_text, iso, parse_salary_text, is_date_only

SOURCE = "bamboohr"
LIST = "https://{slug}.bamboohr.com/careers/list"
DETAIL = "https://{slug}.bamboohr.com/careers/{id}/detail"
JOB = "https://{slug}.bamboohr.com/careers/{id}"
# locationType of the careers JSON: "0" on-site, "1" remote, "2" hybrid (isRemote, when set, wins)
LOCATION_TYPE = {"0": "onsite", "1": "remote", "2": "hybrid"}


def probe(slug, client):
    status, data = client.get_json(LIST.format(slug=slug))
    if status == -4 or (status == 200 and not (isinstance(data, dict) and isinstance(data.get("result"), list))):
        return 404, None  # redirected to the BambooHR marketing site: no such tenant
    return status, None  # the careers page <title> is just "BambooHR": no company name to read


def fetch(slug, client=None, details=60):
    client = client or default_client()
    url = LIST.format(slug=slug)
    status, data = client.get_json(url)
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("result"), list):
        raise FetchError(404 if status in (200, -4) else status, url)
    out = Batch(r for r in data["result"] if isinstance(r, dict) and r.get("id"))
    for item in detail_window(out, details, rotate=False):
        st, d = client.get_json(DETAIL.format(slug=slug, id=item["id"]))
        if st == 200 and isinstance(d, dict) and isinstance((d.get("result") or {}).get("jobOpening"), dict):
            item["_detail"] = d["result"]["jobOpening"]
    return out


def _loc(d):
    if not isinstance(d, dict):
        return None
    parts = [d.get("city"), d.get("state") or d.get("province"), d.get("country") or d.get("addressCountry")]
    return ", ".join(str(p) for p in parts if p) or None


def normalize(raw, slug, company_name=None):
    det = raw.get("_detail") or {}
    locs = [x for x in (_loc(det.get("location")), _loc(det.get("atsLocation")),
                        _loc(raw.get("location")), _loc(raw.get("atsLocation"))) if x]
    if raw.get("isRemote") is True or det.get("isRemote") is True:
        workplace = "remote"
    else:
        workplace = LOCATION_TYPE.get(str(det.get("locationType") or raw.get("locationType") or ""))
    text = html_to_text(det.get("description"))
    comp = det.get("compensation")
    dept = (det.get("departmentLabel") or raw.get("departmentLabel") or "").replace("Department:", "").strip()
    posted = det.get("datePosted")
    url = det.get("jobOpeningShareUrl") or JOB.format(slug=slug, id=raw.get("id"))
    return build_job(
        SOURCE, slug, raw.get("id"), title=det.get("jobOpeningName") or raw.get("jobOpeningName"),
        company_name=company_name, department=dept or None,
        employment_type=det.get("employmentStatusLabel") or raw.get("employmentStatusLabel"),
        url=url, apply_url=url, posted_at=iso(posted), updated_at=None, workplace=workplace,
        locations=list(dict.fromkeys(locs)), description=text,
        salary=parse_salary_text(" ".join(x for x in (comp if isinstance(comp, str) else "", text) if x)),
        posted_precision="approx" if is_date_only(posted) else "exact")
