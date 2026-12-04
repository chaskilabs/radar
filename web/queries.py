"""Read-only queries over engine/data/jobs.db. Every value goes through a ? placeholder.

The only strings ever formatted into SQL are fixed fragments chosen from constants in this file
(never from request input).

What the web shows (mirrors engine/db.py and engine/quality.py, read-only):
  - visible = is_open = 1 AND last_seen >= now - 72 h (cutoff computed here in Python, ISO
    'YYYY-MM-DDTHH:MM:SSZ'; the engine's jobs_last_seen index serves it);
  - LEFT JOIN job_quality q ON q.job_id = jobs.id, hiding COALESCE(q.hidden,0) = 1 (likely fraud);
    jobs the quality pass has not checked yet stay visible. Works without the table too.
  - recruiter: the job's board is marked companies.kind = 'recruiter' (engine/db.py): shown as
    "Publicada por una reclutadora". Works without the column too.
"""
import json
import re
import sqlite3
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import areas as AREAS
import geo_es

PER_PAGE = 25
MAX_PER_PAGE = 100
MAX_PAGE = 400
SUMMARY_CHARS = 600

WORKPLACES = {"remoto": "remote", "hibrido": "hybrid", "presencial": "onsite"}
WORKPLACE_LABEL = {"remote": "Remoto", "hybrid": "Híbrido", "onsite": "Presencial", "unknown": "Sin dato"}
FRESHNESS = {"24h": 1, "3d": 3, "7d": 7}
STALE_HIDE_HOURS = 72   # engine/db.py STALE_HIDE_HOURS: not seen on the company page for longer = hidden
LANGS = ("es", "en", "pt", "de", "fr", "it", "nl")
PERIODS = {"year": "año", "month": "mes", "hour": "hora"}
SOURCES = ("ashby", "greenhouse", "lever", "workable", "getonbrd", "remotive", "linkedin")
SOURCE_LABEL = {"ashby": "Ashby", "greenhouse": "Greenhouse", "lever": "Lever", "workable": "Workable",
                "getonbrd": "Get on Board", "remotive": "Remotive", "linkedin": "LinkedIn"}

# ?empresa=<source>:<company_slug> (the engine's board key). Workday slugs carry "." "/" and capitals
# ("intel.wd1/External"); no ":" in the slug, so the first ":" splits it. Only ever a ? parameter.
EMPRESA_RE = re.compile(r"[a-z][a-z0-9]{1,19}:[A-Za-z0-9][A-Za-z0-9._/-]{0,119}")

# /empresas
CO_PER_PAGE = 50
CO_MAX_PAGE = 200
CO_MINS = ("3", "10")              # minimum eligible jobs (absent = 1)
CO_MODES = ("hibrido", "presencial", "todas")  # absent = remoto (the default)
CO_TOP = 3                         # eligible titles shown per company

# When a job reached the world: the ATS date if present, else when we first saw it.
FRESH_EXPR = "COALESCE(posted_at, first_seen)"

LIST_COLS = ("jobs.id AS id, source, jobs.company_slug AS company_slug, source_label, company_name, title, workplace, location_raw, posted_at, "
             "first_seen, last_seen, salary_min, salary_max, salary_currency, salary_period, "
             "eligibility_scope, eligibility_countries, eligibility_regions, evidence, needs_review, "
             "distribution, url, apply_url, is_open")
QUALITY_COLS = ", q.lang AS lang, q.ghost AS ghost, q.ghost_reasons AS ghost_reasons"
NO_QUALITY_COLS = ", NULL AS lang, NULL AS ghost, NULL AS ghost_reasons"


def has_table(con, name):
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def visible_cutoff(now=None):
    """Oldest last_seen still shown (engine/db.visible_cutoff)."""
    now = now or datetime.now(timezone.utc)
    return iso_utc(now - timedelta(hours=STALE_HIDE_HOURS))


def source_sql(quality):
    return "jobs LEFT JOIN job_quality q ON q.job_id = jobs.id" if quality else "jobs"


def connect_ro(path):
    """Read-only connection. mode=ro at the file level plus query_only at the SQL level."""
    uri = "file:" + path.replace("\\", "/") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=1")
    return con


def iso_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_text(v, n=120):
    v = (v or "").strip()
    return v[:n]


def _int(v, lo, hi, default):
    try:
        i = int(v)
    except (TypeError, ValueError):
        return default
    return min(max(i, lo), hi)


def parse_filters(qs):
    """Turn a parsed query string (dict of lists) into a validated filter dict.

    Unknown or malformed values are dropped, never passed through.
    """
    g = lambda k: (qs.get(k) or [""])[0]
    f = {}
    q = _clean_text(g("q"))
    if q:
        f["q"] = q
    pais = g("pais").strip().upper()
    if len(pais) == 2 and pais.isalpha() and pais.isascii():
        f["pais"] = pais
    if g("modalidad") in WORKPLACES:
        f["modalidad"] = g("modalidad")
    if g("fresco") in FRESHNESS:
        f["fresco"] = g("fresco")
    if g("fuente") in SOURCES:
        f["fuente"] = g("fuente")
    if g("idioma") in LANGS:
        f["idioma"] = g("idioma")
    if AREAS.valid_target(g("area")):
        f["area"] = g("area")
        if g("rel") == "1":
            f["rel"] = "1"
    if g("nivel") in AREAS.LEVEL_POS:
        f["nivel"] = g("nivel")
    emp = g("empresa").strip()
    if EMPRESA_RE.fullmatch(emp) and ".." not in emp:
        f["empresa"] = emp
    sal = g("salario").replace(",", "").replace(".", "").strip()
    if sal.isdigit() and 0 < len(sal) <= 9:
        f["salario"] = int(sal)
        f["periodo"] = g("periodo") if g("periodo") in PERIODS else "year"
    f["pagina"] = _int(g("pagina"), 1, MAX_PAGE, 1)
    return f


def _like(s):
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def area_clauses(f, area_tab):
    """(clauses, params) for the area / specialty / level filters, read from the engine's job_area table. Without
    the table (the area pass has not run yet) a requested filter matches nothing rather than everything."""
    clauses, params = [], []
    if "area" not in f and "nivel" not in f:
        return clauses, params
    if not area_tab:
        return ["1 = 0"], params
    if "area" in f:
        areas, specs, generic = AREAS.expand(f["area"], f.get("rel") == "1")
        ors = []
        if generic:
            ors.append("(spec IS NULL AND area IN (" + ",".join("?" for _ in generic) + "))")
            params += sorted(generic)
        if areas:
            ors.append("area IN (" + ",".join("?" for _ in areas) + ")")
            params += sorted(areas)
        if specs:
            ors.append("spec IN (" + ",".join("?" for _ in specs) + ")")
            params += sorted(specs)
        clauses.append("jobs.id IN (SELECT job_id FROM job_area WHERE " + " OR ".join(ors) + ")")
    if "nivel" in f:
        clauses.append("jobs.id IN (SELECT job_id FROM job_area WHERE level = ?)")
        params.append(f["nivel"])
    return clauses, params


def build_where(f, now=None, quality=False, area_tab=False):
    """Return (where_sql, params) for visible jobs matching filters f (quality: job_quality is joined as q;
    area_tab: the engine's job_area table exists)."""
    now = now or datetime.now(timezone.utc)
    clauses, params = ["is_open = 1", "last_seen >= ?"], [visible_cutoff(now)]
    if quality:
        clauses.append("COALESCE(q.hidden, 0) = 0")
    if "empresa" in f:
        src, slug = f["empresa"].split(":", 1)
        clauses.append("source = ? AND company_slug = ?")  # served by the engine's jobs_board index
        params += [src, slug]
    if f.get("mundo"):
        clauses.append("eligibility_scope = 'global' AND COALESCE(needs_review,0) = 0")
    if "titulo" in f:
        clauses.append("lower(title) LIKE ? ESCAPE '\\'")
        params.append(_like(f["titulo"].lower()))
    if "q" in f:
        like = _like(f["q"].lower())
        # title, company, area and location (the description is not searched: it is ~3.7 KB per row and
        # the in-memory index in jobindex.py cannot hold it; both paths match the same fields)
        clauses.append("(lower(title) LIKE ? ESCAPE '\\' OR lower(company_name) LIKE ? ESCAPE '\\' "
                       "OR lower(COALESCE(department,'')) LIKE ? ESCAPE '\\' "
                       "OR lower(COALESCE(location_raw,'')) LIKE ? ESCAPE '\\')")
        params += [like] * 4
    if "pais" in f:
        # Mirrors engine classify.eligible_for, on stored fields only (never a re-read of the evidence
        # text, which can be a job title): a confirmed row counts when global, when the country is
        # listed, or when a stored region contains it (geo_es.REGION_MEMBERS, which has no AMER); a
        # needs_review row only when the country is listed or a stored LATAM/EU/NA region contains it.
        regions = geo_es.regions_for(f["pais"])
        fixed = [r for r in regions if r in ("LATAM", "EU", "NA")]
        country_sql = "EXISTS (SELECT 1 FROM json_each(COALESCE(eligibility_countries,'[]')) WHERE value = ?)"

        def region_sql(rs):
            return ("EXISTS (SELECT 1 FROM json_each(COALESCE(eligibility_regions,'[]')) WHERE value IN ("
                    + ",".join("?" for _ in rs) + "))")

        ok = ["eligibility_scope = 'global'", country_sql]
        params.append(f["pais"])
        if regions:
            ok.append(region_sql(regions))
            params += regions
        review = [country_sql]
        params.append(f["pais"])
        if fixed:
            review.append(region_sql(fixed))
            params += fixed
        clauses.append("((COALESCE(needs_review,0) = 0 AND (" + " OR ".join(ok) + ")) OR "
                       "(needs_review = 1 AND (" + " OR ".join(review) + ")))")
    if "modalidad" in f:
        clauses.append("workplace = ?")
        params.append(WORKPLACES[f["modalidad"]])
    if "fresco" in f:
        clauses.append(FRESH_EXPR + " >= ?")
        params.append(iso_utc(now - timedelta(days=FRESHNESS[f["fresco"]])))
    if "fuente" in f:
        clauses.append("source = ?")
        params.append(f["fuente"])
    if "salario" in f:
        clauses.append("salary_period = ? AND COALESCE(salary_max, salary_min) >= ?")
        params += [f["periodo"], f["salario"]]
    if "idioma" in f and quality:
        clauses.append("q.lang = ?")
        params.append(f["idioma"])
    ac, ap = area_clauses(f, area_tab)
    clauses += ac
    params += ap
    return " AND ".join(clauses), params


def search(con, f, per_page=PER_PAGE, now=None):
    quality = has_table(con, "job_quality")
    where, params = build_where(f, now, quality, has_table(con, "job_area"))
    src = source_sql(quality)
    total = con.execute("SELECT COUNT(*) FROM " + src + " WHERE " + where, params).fetchone()[0]
    offset = (f.get("pagina", 1) - 1) * per_page
    rows = con.execute("SELECT " + LIST_COLS + (QUALITY_COLS if quality else NO_QUALITY_COLS)
                       + " FROM " + src + " WHERE " + where
                       + " ORDER BY " + FRESH_EXPR + " DESC, jobs.id LIMIT ? OFFSET ?",
                       params + [per_page, offset]).fetchall()
    rec = recruiter_boards(con)
    return total, [job_dict(r, recruiters=rec) for r in rows]


# ---------------------------------------------------------------- companies (/empresas)

def parse_company_filters(qs):
    """/empresas query string -> validated dict. Defaults are left out so links stay clean:
    pais (a country of geo_es.COUNTRIES), modalidad (hibrido|presencial|todas; absent = remoto),
    min (3|10; absent = 1), q (keyword on the title), pagina."""
    g = lambda k: (qs.get(k) or [""])[0]
    f = {}
    pais = g("pais").strip().upper()
    if pais in geo_es.COUNTRIES:
        f["pais"] = pais
    if g("modalidad") in CO_MODES:
        f["modalidad"] = g("modalidad")
    if g("min") in CO_MINS:
        f["min"] = g("min")
    q = " ".join(_clean_text(g("q"), 80).split())
    if q:
        f["q"] = q
    f["pagina"] = _int(g("pagina"), 1, CO_MAX_PAGE, 1)
    return f


def company_query(f):
    """The aggregation filters (shared by the index and the SQL path) for a parse_company_filters dict."""
    out = {}
    if "pais" in f:
        out["pais"] = f["pais"]
    mode = f.get("modalidad", "remoto")
    if mode in WORKPLACES:
        out["modalidad"] = mode
    if "q" in f:
        out["titulo"] = f["q"]
    return out


def company_rows(eligible, pool):
    """Rank companies. eligible: (key, id, name, last_seen, workplace) per eligible job, newest first;
    pool: (key,) per job of the same modality and keyword, any country (the denominator).
    Sorted by eligible count, then share, then name. The name and the top titles come from the newest jobs."""
    rows = {}
    for key, jid, name, seen, wp in eligible:
        r = rows.get(key)
        if r is None:
            r = rows[key] = {"key": key, "name": name, "n": 0, "seen": seen, "wp": Counter(), "top": []}
        r["n"] += 1
        if seen > r["seen"]:
            r["seen"] = seen
        r["wp"][wp or "unknown"] += 1
        if len(r["top"]) < CO_TOP:
            r["top"].append(jid)
    totals = Counter(k for (k,) in pool)
    out = []
    for r in rows.values():
        r["total"] = max(totals.get(r["key"], 0), r["n"])
        r["workplace"] = r.pop("wp").most_common(1)[0][0]
        out.append(r)
    out.sort(key=lambda r: (-r["n"], -r["n"] / r["total"], r["name"].lower(), r["key"]))
    return out


def companies(con, f, now=None):
    """SQL path of jobindex.JobIndex.companies (same rows): used until the index is built, and in tests."""
    quality = has_table(con, "job_quality")
    src = source_sql(quality)
    base = {k: f[k] for k in ("modalidad", "titulo") if k in f}
    where, params = build_where(base, now, quality)
    pool = con.execute("SELECT source || ':' || company_slug FROM " + src + " WHERE " + where, params).fetchall()
    ef = dict(base, **({"pais": f["pais"]} if "pais" in f else {"mundo": True}))
    where, params = build_where(ef, now, quality)
    elig = con.execute("SELECT source || ':' || company_slug, jobs.id, COALESCE(company_name, ''), last_seen, "
                       "COALESCE(workplace, 'unknown') FROM " + src + " WHERE " + where
                       + " ORDER BY " + FRESH_EXPR + " DESC, jobs.id", params).fetchall()
    return company_rows((tuple(r) for r in elig), (tuple(r) for r in pool))


def titles_by_ids(con, ids):
    """{id: title} for these ids (primary-key reads)."""
    if not ids:
        return {}
    rows = con.execute("SELECT id, title FROM jobs WHERE id IN (" + ",".join("?" for _ in ids) + ")",
                       list(ids)).fetchall()
    return {r[0]: r[1] or "" for r in rows}


def countries_with_jobs(con, now=None):
    """SQL path of jobindex.JobIndex.countries_with_jobs: one LIMIT 1 probe per country."""
    quality = has_table(con, "job_quality")
    out = []
    for pais in geo_es.COUNTRIES:
        where, params = build_where({"pais": pais}, now, quality)
        if con.execute("SELECT 1 FROM " + source_sql(quality) + " WHERE " + where + " LIMIT 1", params).fetchone():
            out.append(pais)
    return out


RECRUITER_TTL_S = 60.0
_recruiters = {}  # db file -> (time loaded, frozenset of (source, company_slug))


def recruiter_boards(con, now=None):
    """(source, company_slug) of boards marked companies.kind = 'recruiter'. Cached a minute per db file;
    empty when the table or the column does not exist (older databases)."""
    now = time.monotonic() if now is None else now
    try:
        key = con.execute("PRAGMA database_list").fetchone()[2] or str(id(con))
    except sqlite3.Error:
        key = str(id(con))
    hit = _recruiters.get(key)
    if hit and now - hit[0] < RECRUITER_TTL_S:
        return hit[1]
    try:
        boards = frozenset((r[0], r[1]) for r in con.execute(
            "SELECT ats, slug FROM companies WHERE kind = 'recruiter'"))
    except sqlite3.Error:
        boards = frozenset()
    _recruiters[key] = (now, boards)
    return boards


def rows_by_ids(con, ids):
    """Full rows for these ids, in the given order (primary-key reads: fast even for the wide rows)."""
    if not ids:
        return []
    quality = has_table(con, "job_quality")
    rows = con.execute("SELECT " + LIST_COLS + (QUALITY_COLS if quality else NO_QUALITY_COLS)
                       + " FROM " + source_sql(quality) + " WHERE jobs.id IN (" + ",".join("?" for _ in ids) + ")",
                       list(ids)).fetchall()
    by = {r["id"]: r for r in rows}
    rec = recruiter_boards(con)
    return [job_dict(by[i], recruiters=rec) for i in ids if i in by]


def get_job(con, job_id):
    """A job by id, for its page. Hidden (likely fraud) jobs are not shown; a closed or stale job is, with
    its status, so old links keep working."""
    if not job_id or len(job_id) > 300:
        return None
    quality = has_table(con, "job_quality")
    r = con.execute("SELECT " + LIST_COLS + (QUALITY_COLS if quality else NO_QUALITY_COLS)
                    + ", department, employment_type, description_text"
                    + (", COALESCE(q.hidden, 0) AS hidden" if quality else ", 0 AS hidden")
                    + " FROM " + source_sql(quality) + " WHERE jobs.id = ?", (job_id,)).fetchone()
    if not r or r["hidden"]:
        return None
    return job_dict(r, detail=True, recruiters=recruiter_boards(con))


def _jlist(s):
    try:
        v = json.loads(s or "[]")
        return [str(x) for x in v] if isinstance(v, list) else []
    except ValueError:
        return []


def safe_url(u):
    u = (u or "").strip()
    return u if u.lower().startswith(("https://", "http://")) and len(u) < 2000 else ""


def summary(text, n=SUMMARY_CHARS):
    text = " ".join((text or "").split())
    if len(text) <= n:
        return text
    cut = text[:n].rsplit(" ", 1)[0]
    return cut + " ..."


def job_dict(r, detail=False, recruiters=frozenset()):
    d = {k: r[k] for k in r.keys() if k not in ("description_text", "hidden")}
    d["recruiter"] = (r["source"], r["company_slug"]) in recruiters
    d["eligibility_countries"] = _jlist(r["eligibility_countries"])
    d["eligibility_regions"] = _jlist(r["eligibility_regions"])
    d["evidence_quotes"] = [q.strip() for q in (r["evidence"] or "").split(" || ") if q.strip()]
    d["url"] = safe_url(r["url"])
    d["apply_url"] = safe_url(r["apply_url"])
    d["needs_review"] = bool(r["needs_review"])
    if detail:
        d["summary"] = "" if r["distribution"] == "link_only" else summary(r["description_text"])
    return d


def public_job(d):
    """Shape for /api/jobs: never the full description."""
    keys = ("id", "title", "company_name", "source", "source_label", "workplace", "location_raw",
            "posted_at", "first_seen", "last_seen", "salary_min", "salary_max", "salary_currency",
            "salary_period", "eligibility_scope", "eligibility_countries", "eligibility_regions",
            "evidence_quotes", "needs_review", "url", "lang")
    out = {k: d.get(k) for k in keys}
    out["ghost"] = bool(d.get("ghost"))
    out["recruiter"] = bool(d.get("recruiter"))
    return out


def public_stats(con, now=None):
    """Counts of what the visitor can actually see (visible and not hidden)."""
    quality = has_table(con, "job_quality")
    where, params = build_where({}, now, quality)
    src = source_sql(quality)
    row = con.execute("SELECT COUNT(*), COUNT(DISTINCT source || ':' || company_slug) FROM " + src
                      + " WHERE " + where, params).fetchone()
    return {"open_jobs": row[0], "companies": row[1],
            "last_crawl": con.execute("SELECT MAX(last_seen) FROM jobs").fetchone()[0]}


def owner_stats(con, top=15):
    """Everything for the owner panel. Fixed SQL only."""
    q = lambda sql, p=(): [tuple(r) for r in con.execute(sql, p).fetchall()]
    s = public_stats(con)
    s["all_jobs"] = con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    s["open_all"] = con.execute("SELECT COUNT(*) FROM jobs WHERE is_open=1").fetchone()[0]
    s["crawl_runs"] = crawl_runs(con)
    s["quality"] = quality_summary(con)
    s["by_source"] = q("SELECT source, COUNT(*) FROM jobs WHERE is_open=1 GROUP BY 1 ORDER BY 2 DESC")
    s["by_workplace"] = q("SELECT COALESCE(workplace,'unknown'), COUNT(*) FROM jobs WHERE is_open=1 "
                          "GROUP BY 1 ORDER BY 2 DESC")
    s["by_scope"] = q("SELECT COALESCE(eligibility_scope,'unknown'), COUNT(*) FROM jobs WHERE is_open=1 "
                      "GROUP BY 1 ORDER BY 2 DESC")
    s["by_distribution"] = q("SELECT COALESCE(distribution,'?'), COUNT(*) FROM jobs WHERE is_open=1 GROUP BY 1")
    s["top_countries"] = q("SELECT j.value, COUNT(*) FROM jobs, json_each(COALESCE(eligibility_countries,'[]')) j "
                           "WHERE is_open=1 GROUP BY 1 ORDER BY 2 DESC LIMIT ?", (top,))
    s["regions"] = q("SELECT j.value, COUNT(*) FROM jobs, json_each(COALESCE(eligibility_regions,'[]')) j "
                     "WHERE is_open=1 GROUP BY 1 ORDER BY 2 DESC")
    s["needs_review_total"] = con.execute("SELECT COUNT(*) FROM jobs WHERE is_open=1 AND needs_review=1").fetchone()[0]
    s["needs_review_locations"] = q("SELECT COALESCE(location_raw,'(vacío)'), COUNT(*) FROM jobs "
                                    "WHERE is_open=1 AND needs_review=1 GROUP BY 1 ORDER BY 2 DESC LIMIT ?", (top * 2,))
    s["needs_review_jobs"] = q("SELECT id, title, company_name, location_raw FROM jobs "
                               "WHERE is_open=1 AND needs_review=1 ORDER BY first_seen DESC LIMIT 50")
    s["crawl_freshness"] = q("SELECT source, MAX(last_seen), MIN(last_seen), COUNT(DISTINCT company_slug) "
                             "FROM jobs WHERE is_open=1 GROUP BY 1 ORDER BY 1")
    s["salary"] = q("SELECT salary_period, COUNT(*) FROM jobs WHERE is_open=1 AND salary_min IS NOT NULL "
                    "GROUP BY 1 ORDER BY 2 DESC")
    try:
        s["companies_table"] = q("SELECT status, COUNT(*) FROM companies GROUP BY 1 ORDER BY 2 DESC")
    except sqlite3.Error:
        s["companies_table"] = []
    return s


RUN_COLS = ("started_at", "finished_at", "mode", "boards_crawled", "boards_failed", "jobs_new", "closed_missing",
            "closed_verified", "closed_gone", "closed_stale", "closed_excluded", "duration_s")


def crawl_runs(con, n=20):
    """Last n engine crawl runs (engine/db.py crawl_runs). [] when the table or a column is missing."""
    if not has_table(con, "crawl_runs"):
        return []
    try:
        rows = con.execute("SELECT " + ", ".join(RUN_COLS) + " FROM crawl_runs ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    except sqlite3.Error:
        return []
    return [dict(zip(RUN_COLS, r)) for r in rows]


def quality_summary(con):
    """Hidden / ghost / soft-hint counts and the language mix of open jobs. None without job_quality."""
    if not has_table(con, "job_quality"):
        return None
    try:
        r = con.execute("SELECT COUNT(*), SUM(COALESCE(q.hidden,0)), SUM(COALESCE(q.ghost,0)), "
                        "SUM(CASE WHEN COALESCE(q.ghost,0)=0 AND q.ghost_reasons LIKE '%open_60d%' THEN 1 ELSE 0 END) "
                        "FROM job_quality q JOIN jobs ON jobs.id = q.job_id WHERE jobs.is_open = 1").fetchone()
        langs = [tuple(x) for x in con.execute(
            "SELECT COALESCE(q.lang,'?'), COUNT(*) FROM job_quality q JOIN jobs ON jobs.id = q.job_id "
            "WHERE jobs.is_open = 1 GROUP BY 1 ORDER BY 2 DESC LIMIT 12").fetchall()]
    except sqlite3.Error:
        return None
    return {"checked": r[0] or 0, "hidden": r[1] or 0, "ghost": r[2] or 0, "hint": r[3] or 0, "langs": langs}
