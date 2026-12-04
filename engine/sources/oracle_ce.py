"""Oracle HCM Candidate Experience career sites (the JSON the public site itself calls). Undocumented: may change.

slug = "{host}/{siteNumber}", e.g. "epvw.fa.us6.oraclecloud.com/CX_1" (Interbank). Board key
oracle_ce:{host}/{site}; a display name goes in companies.name (crawl.py --board ... --name Interbank).
List:   GET https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true
        &expand=requisitionList.secondaryLocations,flexFieldsFacet.values
        &finder=findReqs;siteNumber={site},facetsList=...,limit={PAGE},offset={k},sortBy=POSTING_DATES_DESC
        items[0] holds TotalJobsCount, requisitionList (Id, Title, PostedDate, PrimaryLocation,
        PrimaryLocationCountry, WorkplaceTypeCode, secondaryLocations) and the facets (organization names,
        workplace types). Paged until a short or empty page (or offset >= TotalJobsCount). TotalJobsCount can
        be larger than the rows the list returns (Interbank 2026-12-04: 43 counted, 41 rows even with
        limit=100), so it is an upper bound only, never a completeness test.
Detail: GET .../recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;Id="{id}",siteNumber={site}
        ExternalDescriptionStr / ExternalResponsibilitiesStr / ExternalQualificationsStr (HTML),
        ExternalPostedStartDate (timestamp), JobSchedule, JobFunction, workLocation. A job that is gone
        answers 200 with no items (or 404).
Details are cached in site_pages (db.py, like sources/jsonld_site.py), keyed by job id, with a fingerprint
of the job's list fields as lastmod: a detail is fetched again only when the job is new, its list fields
changed, the last fetch failed, or it is older than REFRESH_HOURS; at most `details` per run, new jobs first.
Unchanged jobs re-emit the stored raw posting, so crawl.raw_hash only touches them: a steady-state run is
the list pages plus the few new or changed details.
Expiry: the list is the complete set of the board, so a job missing from it closes (complete fetch). A
detail answering 404/410 or no item is left out of the batch and so closes too, and is checked again after
GONE_RECHECK_HOURS. If a job shows up twice while paging (the list moved under us, so another one may have
been skipped) or a later page fails, the batch is partial: nothing closes and crawl checks unseen jobs with
check_job.
Politeness: only through net.Client (robots.txt of the host checked every run, our User-Agent), policy
min_interval_s 2.0, only the board's own host, which must be an Oracle Cloud host (*.oraclecloud.com).
Terms evidence (2026-12-04) is in policy.py next to the "oracle_ce" entry.
"""
import hashlib
import json
import re

import db as dbm
from net import default_client, FetchError
from sources.common import build_job, Batch
from textutil import html_to_text, iso, is_date_only, now_iso, parse_salary_text

SOURCE = "oracle_ce"
USES_DB = True  # crawl.crawl_board passes its sqlite connection (detail cache in site_pages)
PAGE = 25
MAX_JOBS = 2000
DETAILS = 40               # detail requests per board per run (crawl.py --oracle-details)
REFRESH_HOURS = 168.0      # re-read a stored detail after a week even if the list fields did not change
GONE_RECHECK_HOURS = 24.0  # a listed job whose detail answered gone: look again after this long
LANG = "es"
FACETS = "LOCATIONS;WORK_LOCATIONS;WORKPLACE_TYPES;TITLES;CATEGORIES;ORGANIZATIONS;POSTING_DATES;FLEX_FIELDS"
WORKPLACE = {"ORA_ON_SITE": "onsite", "ORA_ONSITE": "onsite", "ORA_HYBRID": "hybrid", "ORA_REMOTE": "remote",
             "ORA_FULLY_REMOTE": "remote", "ORA_OFF_SITE": "remote"}
# list fields that move on their own (search relevancy, distance, promo flags): not part of the fingerprint
VOLATILE = {"Distance", "Relevancy", "TrendingFlag", "BeFirstToApplyFlag", "HotJobFlag", "MediaThumbURL"}
DETAIL_KEEP = ("Id", "Title", "Category", "RequisitionType", "ExternalPostedStartDate", "ExternalPostedEndDate",
               "JobSchedule", "JobShift", "ContractType", "WorkerType", "JobType", "JobFunction", "StudyLevel",
               "ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr",
               "CorporateDescriptionStr", "OrganizationDescriptionStr", "ContentLocale", "PrimaryLocation",
               "PrimaryLocationCountry", "WorkplaceTypeCode", "WorkplaceType", "Organization", "Department",
               "LegalEmployer", "BusinessUnit", "secondaryLocations", "workLocation", "otherWorkLocations")
_HOST_RX = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
                      r"\.oraclecloud\.com$")
_TOKEN_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def parts(slug):
    """(host, site) of a board; ValueError when the slug is not {oracle host}/{site}."""
    host, _, site = (slug or "").partition("/")
    host = host.strip().lower()
    if not _HOST_RX.match(host) or not _TOKEN_RX.match(site or ""):
        raise ValueError(f"oracle_ce slug must be <host>.oraclecloud.com/<siteNumber>: {slug!r}")
    return host, site


def list_url(slug, offset=0, limit=None):
    host, site = parts(slug)
    limit = PAGE if limit is None else limit
    return (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
            f"&expand=requisitionList.secondaryLocations,flexFieldsFacet.values"
            f"&finder=findReqs;siteNumber={site},facetsList={FACETS},limit={int(limit)},offset={int(offset)},"
            f"sortBy=POSTING_DATES_DESC")


def detail_url(slug, job_id):
    host, site = parts(slug)
    if not _TOKEN_RX.match(str(job_id)):
        raise ValueError(f"bad job id {job_id!r}")
    return (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all"
            f"&onlyData=true&finder=ById;Id=\"{job_id}\",siteNumber={site}")


def job_url(slug, job_id):
    host, site = parts(slug)
    return f"https://{host}/hcmUI/CandidateExperience/{LANG}/sites/{site}/job/{job_id}"


def _search(data):
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return None
    return items[0]


def _board_info(search):
    """Organization names by id, and the workplace type when one facet value covers every job."""
    orgs = {}
    for f in search.get("organizationsFacet") or []:
        if isinstance(f, dict) and f.get("Id") is not None and f.get("Name"):
            orgs[str(f["Id"])] = str(f["Name"])
    wp = None
    facets = [f for f in (search.get("workplaceTypesFacet") or []) if isinstance(f, dict)]
    total = search.get("TotalJobsCount")
    if len(facets) == 1 and total and facets[0].get("TotalCount") == total:
        wp = facets[0].get("Id")
    return orgs, wp


def probe(slug, client):
    """(status, organization name) from a one-job list page."""
    status, data = client.get_json(list_url(slug, 0, 1))
    s = _search(data) if status == 200 else None
    if status == 200 and s is None:
        return 404, None
    if status != 200:
        return status, None
    orgs, _ = _board_info(s)
    return 200, (next(iter(orgs.values())) if len(orgs) == 1 else None)


def _list_row(r):
    return {k: v for k, v in r.items() if k not in VOLATILE}


def fingerprint(row):
    return hashlib.blake2b(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8"),
                           digest_size=10).hexdigest()


def _trim_detail(d):
    return {k: d.get(k) for k in DETAIL_KEEP if d.get(k) not in (None, "", [])}


def _hours(a, b):
    try:
        return dbm.hours_between(a, b)
    except (TypeError, ValueError):
        return 1e9


def _due(fp, cached, now):
    """Detail fetch priority (lower first) or None when the stored copy is good."""
    if cached is None:
        return 0
    c_fp, c_status, c_raw, c_at = cached
    if c_status in (404, 410):
        return 2 if _hours(c_at, now) >= GONE_RECHECK_HOURS else None
    if c_status != 200:
        return 1
    if c_fp != fp:
        return 1
    if _hours(c_at, now) >= REFRESH_HOURS:
        return 3
    return None


def fetch_detail(slug, job_id, client):
    """(status, trimmed detail or None). A gone job answers 200 with no items: reported as 404."""
    status, data = client.get_json(detail_url(slug, job_id))
    if status != 200:
        return status, None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return -4, None
    for it in items:
        if isinstance(it, dict) and str(it.get("Id")) == str(job_id):
            return 200, _trim_detail(it)
    return 404, None


def fetch(slug, client=None, con=None, details=DETAILS, max_jobs=MAX_JOBS, now=None):
    client = client or default_client()
    now = now or now_iso()
    parts(slug)  # validate before any request
    rows, seen, total, offset, orgs, board_wp, dupes = [], set(), None, 0, {}, None, 0
    complete, note = True, ""
    while True:
        url = list_url(slug, offset)
        status, data = client.get_json(url)
        s = _search(data) if status == 200 else None
        if s is None:
            if not rows and total is None:
                raise FetchError(status if status != 200 else -4, url)
            complete, note = False, f"list page at offset {offset} failed ({status})"
            break
        if total is None:
            total = int(s.get("TotalJobsCount") or 0)
            orgs, board_wp = _board_info(s)
        page = [r for r in (s.get("requisitionList") or []) if isinstance(r, dict) and r.get("Id") is not None]
        for r in page:
            rid = str(r["Id"])
            if rid in seen:
                dupes += 1
            elif _TOKEN_RX.match(rid):
                seen.add(rid)
                rows.append(_list_row(r))
        offset += PAGE
        if len(page) < PAGE or offset >= total:
            break
        if offset >= max_jobs:
            complete, note = False, f"capped at {max_jobs} of {total}"
            break
    if complete and dupes:
        complete, note = False, f"{dupes} jobs seen twice while paging (the list moved)"

    cache = {}
    if con is not None:
        cache = {r[0]: (r[1], r[2], r[3], r[4]) for r in con.execute(
            "SELECT url, lastmod, http_status, raw, fetched_at FROM site_pages WHERE source=? AND company_slug=?",
            (SOURCE, slug))}
    fps = {str(r["Id"]): fingerprint(r) for r in rows}
    todo = sorted((p, (cache.get(i) or (None, None, None, ""))[3] or "", i)
                  for i in fps for p in [_due(fps[i], cache.get(i), now)] if p is not None)
    cap = max(0, int(details if details is not None else DETAILS))
    writes, fetched, gone = [], 0, 0
    for _, _, jid in todo[:cap]:
        st, d = fetch_detail(slug, jid, client)
        fetched += 1
        if st == 200:
            row = (fps[jid], 200, json.dumps(d, sort_keys=True, ensure_ascii=False), now)
        elif st in (404, 410, -3):  # gone, or robots says no: never keep showing it
            gone += st != -3
            row = (fps[jid], st if st != -3 else 404, None, now)
        else:  # 429, 5xx, network: keep the stored copy, retry next run
            old = cache.get(jid)
            row = (old[0] if old else None, st, old[2] if old else None, old[3] if old else now)
        cache[jid] = row
        writes.append((SOURCE, slug, jid) + row)

    out = Batch()
    for r in rows:
        jid = str(r["Id"])
        c = cache.get(jid)
        if c and c[1] in (404, 410):
            continue  # detail says gone: left out, so it closes like a missing listing
        det = None
        if c and c[2]:
            try:
                det = json.loads(c[2])
            except ValueError:
                det = None
        out.append({"list": r, "detail": det, "org": orgs.get(str(r.get("OrganizationId"))),
                    "board_workplace": board_wp})
    if con is not None:
        with con:
            con.executemany("INSERT INTO site_pages (source, company_slug, url, lastmod, http_status, raw, fetched_at) "
                            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(source, company_slug, url) DO UPDATE SET "
                            "lastmod=excluded.lastmod, http_status=excluded.http_status, raw=excluded.raw, "
                            "fetched_at=excluded.fetched_at", writes)
            if complete:  # jobs no longer listed: forget their details
                con.executemany("DELETE FROM site_pages WHERE source=? AND company_slug=? AND url=?",
                                [(SOURCE, slug, u) for u in cache if u not in fps])
    out.complete = complete
    left = len(todo) - min(len(todo), cap)
    out.note = (f"{len(rows)} listed (TotalJobsCount {total}), {fetched} details fetched (cap {cap}), {left} left for later, {gone} gone"
                + (f"; {note}" if note else ""))
    return out


def check_job(url, slug, client):
    """Partial board: is this job still up? True / False (gone) / None (cannot tell)."""
    m = re.search(r"/job/([A-Za-z0-9_-]{1,64})(?:[/?#]|$)", url or "")
    if not m:
        return None
    try:
        host, _ = parts(slug)
    except ValueError:
        return None
    if f"://{host}/" not in url:
        return None
    st, _ = fetch_detail(slug, m.group(1), client)
    if st in (404, 410):
        return False
    return True if st == 200 else None


def _loc_text(x):
    """Location name from a secondaryLocations / workLocation entry, or None."""
    if not isinstance(x, dict):
        return None
    if x.get("Name"):
        return str(x["Name"])
    city = x.get("TownOrCity")
    region = x.get("Region2") or x.get("Region1")
    country = x.get("Country")
    parts_ = [str(p) for p in (city, region, country) if p]
    return ", ".join(dict.fromkeys(parts_)) or None


def _cc(x):
    if not isinstance(x, dict):
        return None
    v = x.get("CountryCode") or x.get("Country")
    return v.upper() if isinstance(v, str) and len(v) == 2 else None


def normalize(raw, slug, company_name=None):
    r = raw.get("list") or {}
    d = raw.get("detail") or {}
    jid = str(r.get("Id"))
    locs, hints = [], []
    for loc in [d.get("PrimaryLocation") or r.get("PrimaryLocation")]:
        if loc:
            locs.append(str(loc))
    for x in list(r.get("secondaryLocations") or []) + list(d.get("secondaryLocations") or []) + \
            list(d.get("workLocation") or []) + list(d.get("otherWorkLocations") or []):
        t = _loc_text(x)
        if t and t not in locs:
            locs.append(t)
        c = _cc(x)
        if c and c not in hints:
            hints.append(c)
    cc = d.get("PrimaryLocationCountry") or r.get("PrimaryLocationCountry")
    if isinstance(cc, str) and len(cc) == 2 and cc.upper() not in hints:
        hints.insert(0, cc.upper())
    code = (d.get("WorkplaceTypeCode") or r.get("WorkplaceTypeCode") or raw.get("board_workplace") or "")
    workplace = WORKPLACE.get(str(code).upper())
    sections = []
    for key in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr",
                "CorporateDescriptionStr"):
        t = html_to_text(d.get(key))
        if t and t not in sections:
            sections.append(t)
    text = "\n\n".join(sections) or html_to_text(r.get("ShortDescriptionStr"))
    posted = d.get("ExternalPostedStartDate")
    precision = "exact"
    if not posted:
        posted = r.get("PostedDate")
        precision = "approx" if is_date_only(posted) else "exact"
    url = job_url(slug, jid)
    dept = d.get("JobFunction") or r.get("JobFunction") or d.get("Department") or r.get("Department")
    emp = d.get("JobSchedule") or r.get("JobSchedule") or d.get("WorkerType") or d.get("ContractType")
    return build_job(
        SOURCE, slug, jid, title=d.get("Title") or r.get("Title"),
        company_name=company_name or raw.get("org"), department=dept, employment_type=emp,
        url=url, apply_url=url, posted_at=iso(posted), updated_at=None, workplace=workplace,
        locations=locs, description=text, salary=parse_salary_text(text), country_hints=hints,
        posted_precision=precision)
