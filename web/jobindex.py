"""In-memory index of the visible jobs, so a search never scans the big jobs table per request.

Why: in engine/jobs.db every column the search filters or sorts on (first_seen, last_seen, is_open,
eligibility_*) is stored after description_text (~3.7 KB), so SQLite walks each row's overflow pages:
a search over ~260k open jobs costs 1.5 to 3 s whatever the SQL. This index keeps only the small
fields, is rebuilt by a background thread every REFRESH_SECONDS (one read-only scan, off the request
path), filters and sorts in memory, and the page then reads just its 25 rows by primary key.

Same rules as queries.build_where (checked in tests): visible = open, last_seen within 72 h (checked at
query time), not hidden by job_quality; country eligibility mirrors engine classify.eligible_for.
The keyword matches title, company, area and location (as the SQL path does).

With a taxonomy (match.Taxo) and the engine's job_skills table, the snapshot also carries the compact skills index
used by /para-ti (match.MatchIndex, about 20 bytes per job-skill pair); without either, snap.match is None and
matching is off while search keeps working. Jobs without a job_skills row simply have no skills.
"""
import json
import os
from array import array
from collections import Counter
import pickle
import sys
import threading
import time
from datetime import timedelta

import areas as AREAS
import geo_es
import match as M
import queries as Q

REFRESH_SECONDS = 120
# Warm restarts: the snapshot is also saved to disk (RADAR_INDEX_CACHE, a directory only the radar user can
# write) every SAVE_EVERY builds, and loaded at startup if younger than CACHE_MAX_AGE, so a restart serves
# fast searches within seconds instead of falling back to the slow SQL path while the first build runs.
SAVE_EVERY = 5
CACHE_MAX_AGE = 3600
CACHE_VERSION = 5  # 2: cname, combo / combos; 3: match (skills index); 4: ghost (job_quality.ghost, 1 byte per job)
# 5: area / spec / level (engine job_area, 1 + 2 + 1 bytes per job) and area_version
COMPANY_CACHE_SECONDS = 120  # /empresas aggregation, per (snapshot, country, modality, keyword)
COMPANY_CACHE_MAX = 64


class Snapshot:
    __slots__ = ("ids", "fresh", "seen", "scope", "countries", "regions", "review", "workplace", "source",
                 "sal_period", "sal_value", "lang", "text", "company", "cname", "combo", "combos", "built_at", "build_s",
                 "match", "ghost", "area", "spec", "level", "area_version")


def _set(cache, s):
    """JSON list -> shared frozenset (many jobs carry the same list: keep one object per distinct value)."""
    v = cache.get(s)
    if v is None:
        try:
            lst = json.loads(s or "[]")
        except ValueError:
            lst = []
        v = cache[s] = frozenset(str(x) for x in lst) if isinstance(lst, list) else frozenset()
    return v


class JobIndex:
    def __init__(self, db_path, refresh=REFRESH_SECONDS, log=None, cache_path=None, taxo=None):
        self.db_path = db_path
        self.taxo = taxo  # match.Taxo: builds the skills index for /para-ti when job_skills exists
        self.refresh = refresh
        self.snap = None
        self.log = log or (lambda m: sys.stderr.write(m + "\n"))
        self._lock = threading.Lock()
        self.cache_path = cache_path
        self._builds = 0
        self._companies = {}
        self._countries = None

    @property
    def ready(self):
        return self.snap is not None

    def load_cache(self):
        """Load the on-disk snapshot if present, ours and fresh enough. Returns True when loaded.

        Pickle is safe here only because the file is never external input: this process alone writes it
        (save_cache), into a 0700 directory owned by the service user, with mode 0600; we also refuse a
        file owned by anyone else. Never point RADAR_INDEX_CACHE at a shared or world-writable place."""
        p = self.cache_path
        if not p or not os.path.isfile(p):
            return False
        try:
            st = os.stat(p)
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                self.log("jobindex cache ignored: not owned by this user")
                return False
            if time.time() - st.st_mtime > CACHE_MAX_AGE:
                return False
            t0 = time.perf_counter()
            with open(p, "rb") as fh:
                ver, s = pickle.load(fh)
            if ver != CACHE_VERSION or not isinstance(s, Snapshot):
                return False
            if getattr(s, "area_version", None) != AREAS.VERSION:  # positions follow the area taxonomy: rebuild
                return False
            m = getattr(s, "match", None)
            if m is not None:  # the taxonomy is not pickled: reattach ours, or drop an index built with another one
                if self.taxo is not None and m.version == self.taxo.version:
                    m.taxo = self.taxo
                    if m.weights != M.WEIGHTS:  # a deploy changed the weights: per-job sums follow them
                        m.reweight()
                else:
                    s.match = None
            s.built_at = time.monotonic()
            with self._lock:
                self.snap = s
            self.log(f"jobindex: warm start from cache, {len(s.ids)} jobs in {time.perf_counter() - t0:.1f}s")
            return True
        except Exception as ex:  # a bad cache never blocks startup: the normal build follows
            self.log(f"jobindex cache unreadable: {type(ex).__name__}: {ex}")
            return False

    def save_cache(self, s):
        p = self.cache_path
        if not p:
            return
        try:
            d = os.path.dirname(p)
            os.makedirs(d, mode=0o700, exist_ok=True)
            tmp = p + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                pickle.dump((CACHE_VERSION, s), fh, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, p)
        except Exception as ex:
            self.log(f"jobindex cache save failed: {type(ex).__name__}: {ex}")

    def start(self):
        warm = self.load_cache()
        t = threading.Thread(target=self._loop, args=(warm,), name="jobindex", daemon=True)
        t.start()
        return t

    def _loop(self, warm=False):
        if warm:  # serving from the cache already: refresh later, not in the busy first seconds
            self.warm()
            time.sleep(min(self.refresh, 60))
        while True:
            try:
                s = self.build()
                self._builds += 1
                self.warm()
                if self._builds % SAVE_EVERY == 1:
                    self.save_cache(s)
            except Exception as ex:  # keep serving the previous snapshot (or the SQL path)
                self.log(f"jobindex build failed: {type(ex).__name__}: {ex}")
            time.sleep(self.refresh)

    def warm(self):
        """Off the request path, after a build: the default /empresas pool (remote jobs) and the sitemap's
        country list, so the first visitor after a refresh does not pay for them."""
        try:
            self._ranked({"modalidad": "remoto"})
            self.countries_with_jobs()
        except Exception as ex:
            self.log(f"jobindex warm failed: {type(ex).__name__}: {ex}")

    def build(self, now=None):
        t0 = time.perf_counter()
        con = Q.connect_ro(self.db_path)
        try:
            quality = Q.has_table(con, "job_quality")
            skills = self.taxo is not None and Q.has_table(con, "job_skills")
            areas = Q.has_table(con, "job_area") and bool(AREAS.AREA_IDS)
            now = now or Q.datetime.now(Q.timezone.utc)
            # load a little beyond the cutoff (visibility is re-checked per query against the live cutoff)
            cutoff = Q.iso_utc(now - timedelta(hours=Q.STALE_HIDE_HOURS))
            sql = ("SELECT jobs.id, COALESCE(posted_at, first_seen), last_seen, eligibility_scope, "
                   "eligibility_countries, eligibility_regions, COALESCE(needs_review, 0), workplace, source, "
                   "salary_period, COALESCE(salary_max, salary_min), title, company_name, department, location_raw, "
                   "source || ':' || company_slug, " + ("q.lang, COALESCE(q.ghost, 0)" if quality else "NULL, 0")
                   + (", s.skills, s.required, s.nice, s.titles, s.seniority, s.years_min" if skills else "")
                   + (", ar.area, ar.spec, ar.level" if areas else "")
                   + " FROM " + Q.source_sql(quality)
                   + (" LEFT JOIN job_skills s ON s.job_id = jobs.id" if skills else "")
                   + (" LEFT JOIN job_area ar ON ar.job_id = jobs.id" if areas else "")
                   + " WHERE is_open = 1 AND +last_seen >= ?"
                   + (" AND COALESCE(q.hidden, 0) = 0" if quality else ""))
            # stream rows straight into columns (no list of full rows: keeps the build's peak memory low)
            cache, intern = {}, sys.intern
            ids, fresh, seen, scope, countries, regions, review = [], [], [], [], [], [], []
            workplace, source, sal_period, sal_value, text, company, lang = [], [], [], [], [], [], []
            cname, ghost = [], bytearray()
            area, spec, level = bytearray(), array("H"), bytearray()
            ap, sp, lp = AREAS.AREA_POS, AREAS.SPEC_POS, AREAS.LEVEL_POS
            ka = 24 if skills else 18  # first job_area column
            mb = M.MatchBuilder(self.taxo) if skills else None
            for r in con.execute(sql, (cutoff,)):
                ids.append(r[0])
                fresh.append(r[1] or "")
                seen.append(r[2] or "")
                scope.append(intern(r[3] or "unknown"))
                countries.append(_set(cache, r[4]))
                regions.append(_set(cache, r[5]))
                review.append(bool(r[6]))
                workplace.append(intern(r[7] or "unknown"))
                source.append(intern(r[8] or ""))
                sal_period.append(intern(r[9]) if r[9] else None)
                sal_value.append(r[10])
                text.append("\n".join((x or "").lower() for x in r[11:15]))
                company.append(intern(r[15] or ""))
                lang.append(intern(r[16]) if r[16] else None)
                cname.append(intern(r[12] or ""))
                ghost.append(1 if r[17] else 0)
                if mb is not None:
                    mb.add(r[18], r[19], r[20], r[21], r[22], r[23])
                if areas:
                    area.append(ap.get(r[ka], 0))
                    spec.append(sp.get(r[ka + 1], 0))
                    level.append(lp.get(r[ka + 2], 0))
        finally:
            con.close()
        # same order as the SQL path: ORDER BY COALESCE(posted_at, first_seen) DESC, id
        order = sorted(range(len(ids)), key=lambda i: ids[i])
        order.sort(key=lambda i: fresh[i], reverse=True)
        s = Snapshot()
        for name, col in (("ids", ids), ("fresh", fresh), ("seen", seen), ("scope", scope), ("countries", countries),
                          ("regions", regions), ("review", review), ("workplace", workplace), ("source", source),
                          ("sal_period", sal_period), ("sal_value", sal_value), ("text", text), ("company", company),
                          ("lang", lang), ("cname", cname)):
            setattr(s, name, [col[i] for i in order])
            col.clear()
        # eligibility depends only on (scope, countries, regions, review): number the distinct combinations
        # (a few thousand) so a country test runs once per combination, not once per job
        ids_of = {}
        s.combo = array("I", (ids_of.setdefault(t, len(ids_of))
                              for t in zip(s.scope, s.countries, s.regions, s.review)))
        s.combos = list(ids_of)
        s.ghost = bytearray(ghost[i] for i in order)
        # area / spec / level positions (areas.py), 0 = unknown; None without the engine's job_area table
        s.area = bytearray(area[i] for i in order) if areas else None
        s.spec = array("H", (spec[i] for i in order)) if areas else None
        s.level = bytearray(level[i] for i in order) if areas else None
        s.area_version = AREAS.VERSION
        s.match = mb.finish(order) if mb is not None else None
        s.built_at = time.monotonic()
        s.build_s = time.perf_counter() - t0
        with self._lock:
            self.snap = s
        return s

    # ---------------------------------------------------------------- queries

    def _match(self, s, f, now):
        """Positions (in result order) of the visible jobs that match filters f."""
        now = now or Q.datetime.now(Q.timezone.utc)
        cut = Q.visible_cutoff(now)
        seen = s.seen
        if "empresa" in f:
            emp, comp = f["empresa"], s.company
            idx = [i for i in range(len(s.ids)) if comp[i] == emp and seen[i] >= cut]
        else:
            idx = [i for i in range(len(s.ids)) if seen[i] >= cut]
        if "pais" in f:
            idx = self._eligible(s, idx, f["pais"])
        if f.get("mundo"):
            sc, rv = s.scope, s.review
            idx = [i for i in idx if sc[i] == "global" and not rv[i]]
        if "modalidad" in f:
            want = Q.WORKPLACES[f["modalidad"]]
            wp = s.workplace
            idx = [i for i in idx if wp[i] == want]
        if "fresco" in f:
            since = Q.iso_utc(now - timedelta(days=Q.FRESHNESS[f["fresco"]]))
            fr = s.fresh
            idx = [i for i in idx if fr[i] >= since]
        if "fuente" in f:
            src = s.source
            idx = [i for i in idx if src[i] == f["fuente"]]
        if "salario" in f:
            per, val, floor = s.sal_period, s.sal_value, f["salario"]
            idx = [i for i in idx if per[i] == f["periodo"] and val[i] is not None and val[i] >= floor]
        if "idioma" in f:
            lg = s.lang
            idx = [i for i in idx if lg[i] == f["idioma"]]
        if "area" in f or "nivel" in f:
            idx = self._areas(s, idx, f)
        if "q" in f:
            needle, tx = f["q"].lower(), s.text
            idx = [i for i in idx if needle in tx[i]]
        if "titulo" in f:
            # title only: text is "title<LF>company<LF>...", so the first hit must end before the first newline
            needle, tx = f["titulo"].lower(), s.text
            n, nl = len(needle), "\n"
            idx = [i for i in idx if 0 <= tx[i].find(needle) <= tx[i].find(nl) - n]
        return idx

    @staticmethod
    def _areas(s, idx, f):
        """Area / specialty / level filters (same rules as queries.area_clauses): nothing matches without the data."""
        if getattr(s, "area", None) is None:
            return []
        if "area" in f:
            aps, sps, gps = AREAS.positions(f["area"], f.get("rel") == "1")
            ar, sp = s.area, s.spec
            idx = [i for i in idx if ar[i] in aps or sp[i] in sps or (not sp[i] and ar[i] in gps)]
        if "nivel" in f:
            want, lv = AREAS.LEVEL_POS[f["nivel"]], s.level
            idx = [i for i in idx if lv[i] == want]
        return idx

    @staticmethod
    def _ok_combos(s, pais):
        """Combination numbers eligible for pais. Mirrors engine classify.eligible_for (as queries.build_where):
        confirmed rows count when global, when the country is listed or a stored region contains it;
        needs_review rows only when the country is listed or a stored LATAM/EU/NA region contains it.
        pais None: open to any country (global and confirmed)."""
        if pais is None:
            return frozenset(n for n, (sc, co, rg, rv) in enumerate(s.combos) if sc == "global" and not rv)
        regions = frozenset(geo_es.regions_for(pais))
        fixed = frozenset(r for r in regions if r in ("LATAM", "EU", "NA"))
        return frozenset(n for n, (sc, co, rg, rv) in enumerate(s.combos)
                         if ((not rv) and (sc == "global" or pais in co or not regions.isdisjoint(rg)))
                         or (rv and (pais in co or not fixed.isdisjoint(rg))))

    def _eligible(self, s, idx, pais):
        ok, cb = self._ok_combos(s, pais), s.combo
        return [i for i in idx if cb[i] in ok]

    # ---------------------------------------------------------------- companies (/empresas)

    def _ranked(self, f, now=None):
        """(rows, eligible positions) for the company ranking; see companies(). Cached per snapshot and filter
        set for COMPANY_CACHE_SECONDS (the 72 h visibility cutoff moves by at most that much meanwhile)."""
        s = self.snap
        bucket = time.monotonic() // COMPANY_CACHE_SECONDS
        key = (id(s), f.get("pais"), f.get("modalidad"), f.get("titulo"))
        hit = self._companies.get(key)
        if now is None and hit and hit[0] == bucket:
            return hit[1], hit[2]
        pkey = ("pool", id(s), f.get("modalidad"), f.get("titulo"))
        ph = self._companies.get(pkey)
        if now is None and ph and ph[0] == bucket:
            pool, totals = ph[1], ph[2]
        else:
            pool = self._match(s, {k: f[k] for k in ("modalidad", "titulo") if k in f}, now)
            totals = Counter(map(s.company.__getitem__, pool))
        ok, cb, comp = self._ok_combos(s, f.get("pais")), s.combo, s.company
        elig = [i for i in pool if cb[i] in ok]
        n = Counter(map(comp.__getitem__, elig))
        newest = dict(zip(map(comp.__getitem__, reversed(elig)), reversed(elig)))  # first job per company
        cname = s.cname
        rows = [{"key": k, "name": cname[newest[k]], "n": c, "total": max(totals.get(k, 0), c)} for k, c in n.items()]
        rows.sort(key=lambda r: (-r["n"], -r["n"] / r["total"], r["name"].lower(), r["key"]))
        elig = array("I", elig)
        if now is None:
            if len(self._companies) >= COMPANY_CACHE_MAX:
                self._companies = {k: v for k, v in self._companies.items() if v[0] == bucket and id(s) in k}
                if len(self._companies) >= COMPANY_CACHE_MAX:
                    self._companies.clear()
            self._companies[pkey] = (bucket, pool, totals)
            self._companies[key] = (bucket, rows, elig)
        return rows, elig

    def companies(self, f, now=None):
        """Companies ranked by visible jobs eligible for f["pais"] (or open to any country without one).
        f: pais?, modalidad? (remoto|hibrido|presencial; absent = all), titulo? (keyword on the title).
        Rows have key, name, n, total (same order as Q.companies); company_details() adds seen, workplace and
        top for the rows a page shows, so a request never walks every eligible job in Python."""
        return self._ranked(f, now)[0]

    def company_details(self, f, rows, now=None):
        """Fill seen (latest last_seen), workplace (most common) and top (newest Q.CO_TOP ids) in place, from
        the eligible jobs of just these companies (same values as Q.company_rows)."""
        want = {r["key"] for r in rows if "top" not in r}
        if not want:
            return rows
        s = self.snap
        _, elig = self._ranked(f, now)
        comp, seen, wp, ids = s.company, s.seen, s.workplace, s.ids
        acc = {}
        for i in [i for i in elig if comp[i] in want]:
            acc.setdefault(comp[i], []).append(i)
        for r in rows:
            if "top" in r:
                continue
            lst = acc.get(r["key"], [])
            r["seen"] = max((seen[i] for i in lst), default="")
            r["workplace"] = Counter((wp[i] or "unknown") for i in lst).most_common(1)[0][0] if lst else "unknown"
            r["top"] = [ids[i] for i in lst[:Q.CO_TOP]]
        return rows

    def countries_with_jobs(self, now=None):
        """ISO codes (geo_es.COUNTRIES) with at least one visible eligible job, for the sitemap. Works on the
        distinct eligibility combinations of the visible jobs, cached per snapshot."""
        s = self.snap
        if now is None and self._countries and self._countries[0] == id(s):
            return self._countries[1]
        cb = s.combo
        present = {cb[i] for i in self._match(s, {}, now)}
        out = [pais for pais in geo_es.COUNTRIES if not present.isdisjoint(self._ok_combos(s, pais))]
        if now is None:
            self._countries = (id(s), out)
        return out

    def search(self, con, f, per_page=Q.PER_PAGE, now=None):
        """(total, jobs) like queries.search, from the snapshot plus a primary-key read of the page."""
        s = self.snap
        idx = self._match(s, f, now)
        offset = (f.get("pagina", 1) - 1) * per_page
        ids = [s.ids[i] for i in idx[offset:offset + per_page]]
        return len(idx), Q.rows_by_ids(con, ids)

    def stats(self, con, now=None):
        """Visible jobs and companies (cached a minute per snapshot) and the latest crawl time."""
        s = self.snap
        key = (id(s), int(time.monotonic() // 60))
        cached = getattr(self, "_stats", None)
        if now is not None or not cached or cached[0] != key:
            idx = self._match(s, {}, now)
            comp = s.company
            cached = (key, len(idx), len({comp[i] for i in idx}))
            if now is None:
                self._stats = cached
        return {"open_jobs": cached[1], "companies": cached[2],
                "last_crawl": con.execute("SELECT MAX(last_seen) FROM jobs").fetchone()[0]}
