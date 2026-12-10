"""Workday career sites (cxs JSON used by the public site). Undocumented: may change.

slug = "{tenant}.wd{N}/{site}", e.g. "nvidia.wd5/NVIDIAExternalCareerSite".
List: POST {base}/wday/cxs/{tenant}/{site}/jobs, 20 per page, total capped at 2000 by Workday.
Detail: GET {base}/wday/cxs/{tenant}/{site}{externalPath}: description, startDate, country ISO-2.
robots of the tenant allow /{site}/ and do not list /wday/cxs/; the client checks every run.
posted_at: detail startDate is a day; list postedOn is relative ("Posted 3 Days Ago"). Both approx.
"""
import datetime as _dt
import re

import geo
from net import default_client, FetchError
from sources.common import build_job, Batch
from textutil import html_to_text, iso, parse_salary_text

SOURCE = "workday"
PAGE = 20
WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "on-site": "onsite", "onsite": "onsite",
             "on site": "onsite", "flexible": "hybrid"}
_MULTI_RX = re.compile(r"^\d+\s+locations?$", re.I)
_LEAD_CC_RX = re.compile(r"^([A-Z]{2}),\s")
_REL_RX = re.compile(r"posted\s+(today|yesterday|(\d+)\+?\s+days?\s+ago)", re.I)


def parts(slug):
    host, site = slug.split("/", 1)
    tenant = host.split(".")[0]
    base = f"https://{host}.myworkdayjobs.com"
    return base, f"{base}/wday/cxs/{tenant}/{site}", site, tenant


def _body(offset, limit=PAGE):
    return {"appliedFacets": {}, "limit": limit, "offset": offset, "searchText": ""}


def probe(slug, client):
    base, cxs, _, _ = parts(slug)
    status, data = client.post_json(cxs + "/jobs", _body(0, 1))
    return status, None


def fetch(slug, client=None, details=20, max_jobs=2000):
    """List up to max_jobs postings (Workday itself stops at 2000); pull the detail of the first
    `details` ones. A board listed in full is complete; past 2000 it is partial and crawl.py checks
    the unseen listings one by one with check_job()."""
    client = client or default_client()
    base, cxs, _, _ = parts(slug)
    out, total, offset = Batch(), None, 0
    while True:
        url = cxs + "/jobs"
        status, data = client.post_json(url, _body(offset))
        if status != 200 or data is None:
            if not out:
                raise FetchError(status, url)
            out.complete = False  # a later page failed: keep what we have, close nothing
            break
        if total is None:
            total = data.get("total") or 0  # Workday sends the total on the first page only
        page = data.get("jobPostings") or []
        out.extend(page)
        offset += PAGE
        if not page or offset >= total:
            break
        if offset >= max_jobs:
            out.complete = False
            out.note = f"capped at {max_jobs} of {total}"
            break
    if total and total >= 2000:
        out.complete = False  # Workday caps listings at 2000: we cannot see the rest
    for raw in out[:details]:
        path = raw.get("externalPath")
        if not path:
            continue
        status, d = client.get_json(cxs + path)
        if status == 200 and isinstance(d, dict):
            raw["_detail"] = d.get("jobPostingInfo") or {}
            raw["_org"] = (d.get("hiringOrganization") or {}).get("name")
    return out


def check_job(url, slug, client):
    """Is one stored listing still open? Used for partial boards (more than 2000 jobs, or a page that
    failed). True: open. False: Workday answers 404/410 for it. None: cannot tell (429, 5xx, network,
    robots, unexpected body): nothing changes."""
    _, cxs, _, _ = parts(slug)
    i = (url or "").find("/job/")
    if i < 0:
        return None
    status, d = client.get_json(cxs + url[i:].split("?", 1)[0])
    if status in (404, 410):
        return False
    if status == 200 and isinstance(d, dict) and d.get("jobPostingInfo"):
        return True
    return None


def relative_date(posted_on, now=None):
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' -> YYYY-MM-DD; '30+ Days' -> None."""
    m = _REL_RX.search(posted_on or "")
    if not m or "+" in (posted_on or ""):
        return None
    now = now or _dt.datetime.now(_dt.timezone.utc)
    w = m.group(1).lower()
    days = 0 if w == "today" else 1 if w == "yesterday" else int(m.group(2))
    return (now - _dt.timedelta(days=days)).strftime("%Y-%m-%d")


def normalize(raw, slug, company_name=None, now=None):
    base, _, site, _ = parts(slug)
    d = raw.get("_detail") or {}
    locs = []
    for loc in [d.get("location")] + list(d.get("additionalLocations") or []) + [raw.get("locationsText")]:
        if isinstance(loc, str) and "_" in loc:  # "GCG_Colombia_Bogota": underscores hide the country words
            loc = loc.replace("_", " ")
        if loc and not _MULTI_RX.match(loc.strip()) and loc not in locs:
            locs.append(loc)
    hints = []
    cc = ((d.get("jobRequisitionLocation") or {}).get("country") or {}).get("alpha2Code")
    if cc:
        hints.append(cc)
    for loc in locs:  # Workday writes "PH, Taguig", "DE, Kempten": a leading ISO-2 code is the country
        m = _LEAD_CC_RX.match(loc)
        if m and m.group(1) in geo.ISO2 and m.group(1) not in hints:
            hints.append(m.group(1))
    text = html_to_text(d.get("jobDescription"))
    posted = d.get("startDate") or relative_date(raw.get("postedOn") or d.get("postedOn"), now)
    path = raw.get("externalPath") or ""
    job_id = (raw.get("bulletFields") or [None])[0] or d.get("jobReqId") or path.rsplit("_", 1)[-1] or path
    url = d.get("externalUrl") or f"{base}/{site}{path}"
    return build_job(
        SOURCE, slug, job_id, title=d.get("title") or raw.get("title"),
        company_name=company_name or raw.get("_org"), employment_type=d.get("timeType"),
        url=url, apply_url=url, posted_at=iso(posted), updated_at=None,
        workplace=WORKPLACE.get((d.get("remoteType") or "").strip().lower()), locations=locs,
        description=text, salary=parse_salary_text(text), country_hints=hints,
        posted_precision="approx")
