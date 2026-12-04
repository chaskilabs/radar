"""CV matching for /para-ti: the anonymous profile, its strict validation, a compact skills index over the visible
jobs, and the ranking. No AI: an IDF-weighted skill overlap with documented, tunable weights (WEIGHTS).

Privacy: the browser reads the CV and sends only ids (skills, titles, languages), a seniority word, years, the
country and filters. Nothing here logs, stores or caches a profile; it lives for one request.

Data: engine/skills/{skills,titles,rules}.json (the taxonomy; same version as the browser's static/match.*.json,
checked in tests) and the engine's job_skills table, read by jobindex.build() through MatchBuilder.

Index layout (MatchIndex, per snapshot, positions = jobindex result order):
  off  array('I') n+1        start of each job's skills in sid / sst
  sid  array('H')            skill index (taxonomy order)
  sst  array('B')            where the ad asks it: 2 required, 1 nice-to-have, 0 elsewhere (duties, plain text)
  titles list                per job, a shared tuple of title indexes (few distinct values)
  sen, yrs array('b')        seniority rank index / years_min, -1 when unknown
  post  [skill][status]      array('I') of job positions (the inverted index the ranking walks)
  tpost [title]              array('I') of job positions
  w     array('f')           skill weight: min(IDF_CAP, ln(1 + N/df)) x WEIGHTS["broad"] for broad skills, 0 for
                             languages (spoken languages are requirements, not evidence of fit)
  jw    3 x array('f')       per job: sum of w over its required / nice / other skills
"""
import hashlib
import heapq
import json
import math
import os
import re
import sys
from array import array
from datetime import timedelta
from itertools import compress

import areas as AREAS
import geo_es
import queries as Q

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.normpath(os.path.join(HERE, "..", "engine", "skills"))

# ------------------------------------------------------------------------------------------------ scoring
# score = fit + title + fresh - missing - languages - seniority - years
#   fit       coverage ** COV_EXP * evidence ** EV_EXP, both in 0..1:
#               coverage = weighted share of what the job asks that the candidate has (required counts "req",
#                          other mentions "other", nice-to-have "nice"); credit 1 for a skill the candidate lists,
#                          "implied" for a parent skill (has postgresql, job asks sql), "reverse" for a child
#                          (has sql, job asks postgresql)
#               evidence = 1 - exp(-matched weight / EV_SCALE): a job matched on one generic skill is weak evidence
#   title     +title_exact when the job title is one of the candidate's titles, +title_family when it is in the
#             same family, -title_other when the job has a title of another family, -title_none when the job title
#             is not one the taxonomy knows (all three only when the candidate has titles)
#   und       -und when the ad's language could not be detected (kept, but often a language the visitor lacks)
#   missing   missing_req x (required weight the candidate lacks / the job's required weight)
#   languages missing_lang per spoken language the ad requires and the candidate does not list (max 2)
#   seniority sen_up per level the job is above the candidate, sen_down per level below (capped at sen_max)
#   years     years_step per year short beyond years_grace (capped at years_max)
#   fresh     fresh3 for jobs published in the last 3 days, fresh7 in the last 7; -old for jobs published more than
#             old_days ago
#   area      the job's functional area (engine job_area) against the profile's areas (most likely first, weighted
#             AREA_POS_W by position): +area_spec for the same specialty, +area_area for the same area (one family of
#             work), +area_near for an adjacent one (areas.json "related"), the best of them; -area_other when both are
#             known and nothing relates. Areas are never a hard filter here.
#   level     with a profile level and a known job level (practicas..direccion), lvl_step per step beyond the first
#             (capped at lvl_max): a jefatura CV is far from an internship; the seniority term above is then skipped
#   ghost     a job the quality pass flags as a likely ghost (reposted, evergreen pool, posted 90+ days) keeps only
#             ghost_mult of a positive score: it can still appear, never ahead of an otherwise equal live offer
# Labels: "Encaje alto" >= label_high, "Encaje medio" >= label_mid, else "Encaje bajo".
WEIGHTS = {  # tuned 2026-12-04 on the 4 tuning CVs (tests/match_eval): P@10 0.59 -> 0.71
    "req": 1.0, "other": 0.75, "nice": 0.45,
    "broad": 0.3, "idf_cap": 6.0,
    "implied": 0.8, "reverse": 0.35,
    "cov_exp": 0.6, "ev_exp": 0.8, "ev_scale": 16.0,
    "title_exact": 0.30, "title_family": 0.05, "title_other": 0.25, "title_none": 0.15, "und": 0.15,
    "noskill_fit": 0.30,
    "missing_req": 0.35, "missing_lang": 0.30,
    "sen_up": 0.08, "sen_down": 0.10, "sen_max": 0.30,
    "years_grace": 1, "years_step": 0.05, "years_max": 0.25,
    "fresh3": 0.03, "fresh7": 0.015, "old_days": 120, "old": 0.10, "ghost_mult": 0.6,
    "area_spec": 0.10, "area_area": 0.06, "area_near": 0.03, "area_other": 0.05,
    "lvl_step": 0.06, "lvl_max": 0.24,
    "label_high": 0.70, "label_mid": 0.45,
}
STAGE1 = 400          # candidates kept after the fast pass, re-scored exactly
MAX_PER_COMPANY = 3   # results per company (the same ad posted in many cities would fill the page)
PER_PAGE = 25
MAX_PAGES = 4
# seniority distance on a numeric ladder (rules.json rank order is not a distance: lead vs staff vs principal)
LEVEL = {"intern": 0, "junior": 1, "mid": 2, "senior": 3, "lead": 3.5, "staff": 4, "principal": 4.5, "head": 5,
         "director": 5.5, "executive": 6}

# ------------------------------------------------------------------------------------------------ profile limits
MAX_BODY = 4096
MAX_SKILLS = 80
MAX_TITLES = 12
MAX_LANGS = 12
MAX_YEARS = 60
MAX_AREAS = 6
AREA_POS_W = (1.0, 0.7, 0.5, 0.4, 0.3, 0.3)  # weight of the profile's 1st, 2nd... area
PROFILE_KEYS = frozenset(("s", "t", "n", "y", "l", "p", "m", "f", "i", "pg", "a", "v"))

FAMILY_LABEL = {"software": "Software", "data": "Datos", "sales": "Ventas", "finance": "Finanzas",
                "logistics": "Logística", "marketing": "Marketing", "healthcare": "Salud",
                "engineering": "Ingeniería", "design": "Diseño", "it": "TI", "support": "Atención al cliente",
                "operations": "Operaciones", "education": "Educación", "hospitality": "Hostelería",
                "product": "Producto", "hr": "Recursos humanos", "security": "Ciberseguridad", "retail": "Comercio",
                "legal": "Legal", "admin": "Administración", "research": "Investigación"}
SENIORITY_LABEL = {"intern": "Prácticas", "junior": "Junior", "mid": "Intermedio", "senior": "Senior",
                   "lead": "Lead", "staff": "Staff", "principal": "Principal", "head": "Head",
                   "director": "Director/a", "executive": "Ejecutivo/a"}


class Taxo:
    """The server's view of the taxonomy: ids, labels, categories, broad flags and the implies hierarchy."""

    def __init__(self, skills_dir=SKILLS_DIR):
        with open(os.path.join(skills_dir, "skills.json"), encoding="utf-8") as fh:
            sk = json.load(fh)
        with open(os.path.join(skills_dir, "titles.json"), encoding="utf-8") as fh:
            ti = json.load(fh)
        with open(os.path.join(skills_dir, "rules.json"), encoding="utf-8") as fh:
            rules = json.load(fh)
        body = json.dumps(rules, ensure_ascii=False, sort_keys=True, separators=(",", ":"))  # = skillmatch.rules_version
        self.version = (sk.get("version", "") + "+" + ti.get("version", "") + "+"
                        + hashlib.sha1(body.encode("utf-8")).hexdigest()[:12])
        items = sk["items"]
        self.skill_ids = [it["id"] for it in items]
        self.sid = {s: i for i, s in enumerate(self.skill_ids)}
        self.label = [it.get("es") or it.get("en") or it["id"] for it in items]
        self.cat = [it.get("cat") or "" for it in items]
        self.broad = bytearray(1 if it.get("broad") else 0 for it in items)
        self.is_lang = bytearray(1 if s.startswith("lang_") else 0 for s in self.skill_ids)
        self.lang_code = [s[5:] if s.startswith("lang_") and len(s) == 7 else None for s in self.skill_ids]
        self.parents = [tuple(self.sid[p] for p in it.get("implies", ()) if p in self.sid) for it in items]
        self.ancestors = []
        for i in range(len(items)):
            seen, stack = set(), list(self.parents[i])
            while stack:
                p = stack.pop()
                if p not in seen and p != i:
                    seen.add(p)
                    stack.extend(self.parents[p])
            self.ancestors.append(tuple(sorted(seen)))
        kids = [[] for _ in items]
        for i, ps in enumerate(self.parents):
            for p in ps:
                kids[p].append(i)
        self.children = [tuple(k) for k in kids]
        titems = ti["items"]
        self.title_ids = [it["id"] for it in titems]
        self.tid = {t: i for i, t in enumerate(self.title_ids)}
        self.title_label = [it.get("es") or it.get("en") or it["id"] for it in titems]
        self.title_family = [it.get("family") or "" for it in titems]
        self.sen_rank = list(rules["seniority"]["rank"])


def load_taxo(skills_dir=SKILLS_DIR, log=None):
    """Taxo or None when the taxonomy files are missing (matching is then off; the rest of the site works)."""
    try:
        return Taxo(skills_dir)
    except (OSError, ValueError, KeyError) as ex:
        (log or (lambda m: sys.stderr.write(m + "\n")))(f"match: taxonomy unavailable ({type(ex).__name__})")
        return None


# ------------------------------------------------------------------------------------------------ profile

class Profile:
    __slots__ = ("skills", "titles", "seniority", "years", "langs", "pais", "modalidad", "fresco", "idioma", "pagina",
                 "areas", "level")


def _str_list(v, limit, valid):
    if not isinstance(v, list) or len(v) > limit:
        return None
    out = []
    for x in v:
        if not isinstance(x, str) or len(x) > 64 or x not in valid or x in out:
            return None
        out.append(x)
    return out


def _choice(d, key, allowed):
    v = d.get(key, "")
    if v is None:
        v = ""
    if not isinstance(v, str) or (v and v not in allowed):
        raise ValueError(key)
    return v


def parse_profile(raw, taxo):
    """The request body (bytes) -> Profile, or raise ValueError. Strict: only known keys, exact types, ids that exist
    in the taxonomy, bounded sizes. The error never carries the body."""
    if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) > MAX_BODY:
        raise ValueError("size")
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("json") from None
    if not isinstance(d, dict) or not set(d) <= PROFILE_KEYS:
        raise ValueError("keys")
    skills = _str_list(d.get("s", []), MAX_SKILLS, taxo.sid)
    if skills is None or any(taxo.is_lang[taxo.sid[s]] for s in skills):
        raise ValueError("s")
    titles = _str_list(d.get("t", []), MAX_TITLES, taxo.tid)
    if titles is None:
        raise ValueError("t")
    langs = _str_list(d.get("l", []), MAX_LANGS, taxo.sid)
    if langs is None or not all(taxo.is_lang[taxo.sid[s]] for s in langs):
        raise ValueError("l")
    years = d.get("y")
    if years is not None and (type(years) is not int or not 0 <= years <= MAX_YEARS):
        raise ValueError("y")
    pg = d.get("pg", 1)
    if type(pg) is not int or not 1 <= pg <= MAX_PAGES:
        raise ValueError("pg")
    areas = d.get("a", [])
    if not isinstance(areas, list) or len(areas) > MAX_AREAS or len(set(map(str, areas))) != len(areas)             or not all(AREAS.valid_target(x) for x in areas):
        raise ValueError("a")
    p = Profile()
    p.seniority = _choice(d, "n", taxo.sen_rank) or None
    p.pais = _choice(d, "p", geo_es.COUNTRIES) or None
    p.modalidad = _choice(d, "m", Q.WORKPLACES) or None
    p.fresco = _choice(d, "f", Q.FRESHNESS) or None
    p.idioma = _choice(d, "i", Q.LANGS) or None
    p.skills = [taxo.sid[s] for s in skills]
    p.titles = [taxo.tid[t] for t in titles]
    p.langs = [taxo.sid[s] for s in langs]
    p.years = years
    p.pagina = pg
    p.areas = list(areas)
    p.level = _choice(d, "v", AREAS.LEVEL_POS) or None
    return p


# ------------------------------------------------------------------------------------------------ index

def _ids(raw):
    """A job_skills JSON list of ids (written by json.dumps: '["a", "b"]') -> list of str. Fast path for the plain
    form, json.loads otherwise; anything malformed is an empty list."""
    if not raw or raw == "[]":
        return []
    if raw.startswith('["') and raw.endswith('"]') and "\\" not in raw:
        return raw[2:-2].split('", "')
    try:
        v = json.loads(raw)
    except ValueError:
        return []
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


class MatchIndex:
    __slots__ = ("taxo", "version", "off", "sid", "sst", "titles", "sen", "yrs", "post", "tpost", "df", "w", "jwr",
                 "jwn", "jwo", "n", "weights")

    def __getstate__(self):  # the on-disk cache never holds the taxonomy (reattached by jobindex.load_cache)
        return {k: getattr(self, k) for k in self.__slots__ if k != "taxo"}

    def __setstate__(self, state):
        self.taxo = None
        for k, v in state.items():
            setattr(self, k, v)

    def reweight(self, weights=None):
        """(Re)compute skill weights and per-job weight sums for these WEIGHTS (broad, idf_cap)."""
        W = weights or WEIGHTS
        t, n = self.taxo, max(1, self.n)
        self.weights = dict(W)
        w = array("f", [0.0]) * len(t.skill_ids)
        for s, d in enumerate(self.df):
            if d and not t.is_lang[s]:
                w[s] = min(W["idf_cap"], math.log(1.0 + n / d)) * (W["broad"] if t.broad[s] else 1.0)
        self.w = w
        jwr, jwn, jwo = array("f", [0.0]) * self.n, array("f", [0.0]) * self.n, array("f", [0.0]) * self.n
        off, sid, sst = self.off, self.sid, self.sst
        for p in range(self.n):
            r = q = o = 0.0
            for k in range(off[p], off[p + 1]):
                x = w[sid[k]]
                st = sst[k]
                if st == 2:
                    r += x
                elif st == 1:
                    q += x
                else:
                    o += x
            jwr[p], jwn[p], jwo[p] = r, q, o
        self.jwr, self.jwn, self.jwo = jwr, jwn, jwo
        return self

    def nbytes(self):
        """Approximate memory of the arrays (for the build log and the RAM report)."""
        b = sum(a.itemsize * len(a) + 64 for a in (self.off, self.sid, self.sst, self.sen, self.yrs, self.w,
                                                    self.jwr, self.jwn, self.jwo))
        b += sum(a.itemsize * len(a) + 64 for ps in self.post for a in ps)
        b += sum(a.itemsize * len(a) + 64 for a in self.tpost)
        b += 8 * len(self.titles) + 56
        return b


class MatchBuilder:
    """Fed one DB row at a time (in the build's read order), then finish(order) lays it out in result order."""

    def __init__(self, taxo):
        self.taxo = taxo
        self.off = array("I", [0])
        self.sid = array("H")
        self.sst = array("B")
        self.titles = []
        self.sen = array("b")
        self.yrs = array("b")
        self._tcache = {}
        self._rank = {lvl: i for i, lvl in enumerate(taxo.sen_rank)}

    def add(self, skills, required, nice, titles, seniority, years):
        t = self.taxo
        sid_of = t.sid
        req = set(_ids(required))
        nic = set(_ids(nice))
        for s in _ids(skills):
            k = sid_of.get(s)
            if k is not None:
                self.sid.append(k)
                self.sst.append(2 if s in req else 1 if s in nic else 0)
        self.off.append(len(self.sid))
        tt = self._tcache.get(titles)
        if tt is None:
            tt = self._tcache[titles] = tuple(t.tid[x] for x in _ids(titles) if x in t.tid)
        self.titles.append(tt)
        self.sen.append(self._rank.get(seniority, -1))
        self.yrs.append(years if isinstance(years, int) and 0 <= years <= 100 else -1)

    def add_empty(self):
        self.add(None, None, None, None, None, None)

    def finish(self, order, weights=None):
        t = self.taxo
        n = len(order)
        mi = MatchIndex()
        mi.taxo, mi.n, mi.version = t, n, t.version
        off, sid, sst = array("I", [0]), array("H"), array("B")
        o0, s0, st0 = self.off, self.sid, self.sst
        for r in order:
            a, b = o0[r], o0[r + 1]
            if b > a:
                sid.extend(s0[a:b])
                sst.extend(st0[a:b])
            off.append(len(sid))
        self.off = self.sid = self.sst = None
        mi.off, mi.sid, mi.sst = off, sid, sst
        mi.titles = [self.titles[r] for r in order]
        mi.sen = array("b", (self.sen[r] for r in order))
        mi.yrs = array("b", (self.yrs[r] for r in order))
        self.titles = self.sen = self.yrs = None
        ns = len(t.skill_ids)
        post = [(array("I"), array("I"), array("I")) for _ in range(ns)]
        for p in range(n):
            for k in range(off[p], off[p + 1]):
                post[sid[k]][sst[k]].append(p)
        mi.post = post
        mi.df = [len(a) + len(b) + len(c) for a, b, c in post]
        tpost = [array("I") for _ in t.title_ids]
        for p, tt in enumerate(mi.titles):
            for x in tt:
                tpost[x].append(p)
        mi.tpost = tpost
        return mi.reweight(weights)


# ------------------------------------------------------------------------------------------------ ranking

def _credits(t, prof, W):
    """{skill index: credit} for the candidate: 1 for listed skills, W["implied"] for their ancestors, W["reverse"]
    for their direct children (a job asking a more specific skill)."""
    cred = {x: 1.0 for x in prof.skills}
    for x in prof.skills:
        for a in t.ancestors[x]:
            if cred.get(a, 0.0) < W["implied"]:
                cred[a] = W["implied"]
    if W["reverse"] > 0:
        for x in prof.skills:
            for c in t.children[x]:
                if c not in cred:
                    cred[c] = W["reverse"]
    return cred


def area_scorer(snap, prof, W):
    """p -> (score term, relation) for the area term, or None when it cannot apply (no profile areas, no data)."""
    areas = getattr(prof, "areas", None) or []
    sa = getattr(snap, "area", None)
    if not areas or sa is None:
        return None
    ss = snap.spec
    cache = {}
    ids_a, ids_s = AREAS.AREA_IDS, AREAS.SPEC_IDS

    def term(p):
        a = sa[p]
        if not a:
            return 0.0, None
        sp = ss[p]
        key = (a, sp)
        hit = cache.get(key)
        if hit is None:
            ja, js = ids_a[a - 1], (ids_s[sp - 1] if sp else None)
            best, kind = 0.0, None
            for k, t in enumerate(areas):
                rel = AREAS.relation(ja, js, t)
                if rel:
                    v = AREA_POS_W[k] * W["area_" + rel]
                    if v > best:
                        best, kind = v, rel
            hit = cache[key] = (best, kind) if kind else (-W["area_other"], "other")
        return hit
    return term


def candidates(snap, mi, prof, now, ok_combos, W):
    """(positions passing the hard filters, acc) where acc[p] is the job's matched weight."""
    n = mi.n
    t = mi.taxo
    cred = _credits(t, prof, W)
    acc = [0.0] * n
    wr, wo, wn = W["req"], W["other"], W["nice"]
    w = mi.w
    for x, c in cred.items():
        base = w[x] * c
        if not base:
            continue
        pr, pn, po = mi.post[x][2], mi.post[x][1], mi.post[x][0]
        a = base * wr
        for p in pr:
            acc[p] += a
        a = base * wo
        for p in po:
            acc[p] += a
        a = base * wn
        for p in pn:
            acc[p] += a
    for x in prof.titles:  # a job whose title is the candidate's is a candidate even without extracted skills
        for p in mi.tpost[x]:
            if not acc[p]:
                acc[p] = 1e-9
    cands = list(compress(range(n), acc))
    cut = Q.visible_cutoff(now)
    seen = snap.seen
    cands = [p for p in cands if seen[p] >= cut]
    cb = snap.combo
    cands = [p for p in cands if cb[p] in ok_combos]
    if prof.langs:
        allowed = {t.lang_code[x] for x in prof.langs if t.lang_code[x]} | {None, "und"}
        lg = snap.lang
        cands = [p for p in cands if lg[p] in allowed]
    if prof.idioma:
        lg, want = snap.lang, prof.idioma
        cands = [p for p in cands if lg[p] == want]
    if prof.modalidad:
        wp, want = snap.workplace, Q.WORKPLACES[prof.modalidad]
        cands = [p for p in cands if wp[p] == want]
    if prof.fresco:
        since = Q.iso_utc(now - timedelta(days=Q.FRESHNESS[prof.fresco]))
        fr = snap.fresh
        cands = [p for p in cands if fr[p] >= since]
    return cands, acc, cred


def rank(snap, mi, prof, ok_combos, now=None, weights=None, limit=None):
    """(total candidates, ranked results) for a Profile. Each result: dict with pos, id, score, label and the
    explanation (matched / asked skill indexes, missing required skills and languages, title match, years)."""
    W = weights or mi.weights or WEIGHTS
    now = now or Q.datetime.now(Q.timezone.utc)
    t = mi.taxo
    cands, acc, cred = candidates(snap, mi, prof, now, ok_combos, W)
    if not cands:
        return 0, []
    wr, wo, wn = W["req"], W["other"], W["nice"]
    jwr, jwn, jwo = mi.jwr, mi.jwn, mi.jwo
    ce, ee, es = W["cov_exp"], W["ev_exp"], W["ev_scale"]
    tset = set(prof.titles)
    fams = {t.title_family[x] for x in prof.titles}
    titles = mi.titles
    te, tf, to, tn = W["title_exact"], W["title_family"], W["title_other"], W["title_none"]
    nofit = W["noskill_fit"]
    exp = math.exp

    def title_term(p):
        tt = titles[p]
        if not tset:
            return 0.0, None
        if not tt:
            return -tn, None
        if not tset.isdisjoint(tt):
            return te, "exact"
        if any(t.title_family[x] in fams for x in tt):
            return tf, "family"
        return -to, "other"

    def fit(p):
        tot = wr * jwr[p] + wo * jwo[p] + wn * jwn[p]
        a = acc[p]
        if tot <= 0:
            return nofit
        return (a / tot) ** ce * (1.0 - exp(-a / es)) ** ee

    aterm = area_scorer(snap, prof, W)

    def stage1(p):
        return fit(p) + title_term(p)[0] + (aterm(p)[0] if aterm else 0.0)

    top = heapq.nlargest(STAGE1, cands, key=stage1)
    since3 = Q.iso_utc(now - timedelta(days=3))
    since7 = Q.iso_utc(now - timedelta(days=7))
    since_old = Q.iso_utc(now - timedelta(days=W["old_days"]))
    ghosts = getattr(snap, "ghost", None)
    langs = set(prof.langs)
    cand_level = LEVEL.get(prof.seniority) if prof.seniority else None
    plevel = AREAS.LEVEL_RANK.get(getattr(prof, "level", None) or "")
    slevel = getattr(snap, "level", None) if plevel is not None else None
    off, sid, sst, w = mi.off, mi.sid, mi.sst, mi.w
    out = []
    for p in top:
        f = fit(p)
        tb, tkind = title_term(p)
        matched, asked, missing, miss_lang, matched_nice = [], 0, [], [], []
        miss_w = 0.0
        for k in range(off[p], off[p + 1]):
            x, st = sid[k], sst[k]
            if t.is_lang[x]:
                if st == 2 and x not in langs:
                    miss_lang.append(x)
                continue
            c = cred.get(x, 0.0)
            if st == 2:
                miss_w += w[x] * (1.0 - c)
                if c < 0.5 and not t.broad[x]:  # "Te falta" names specific requirements only
                    missing.append(x)
            if st != 1:
                asked += 1
                if c >= 0.5:
                    matched.append((st != 2, -w[x], x))
            elif c >= 0.5:
                matched_nice.append(x)
        pen = W["missing_req"] * (miss_w / jwr[p]) if jwr[p] > 0 else 0.0
        pen += W["missing_lang"] * min(2, len(miss_lang))
        lvl = mi.sen[p]
        jl = slevel[p] if slevel is not None else 0
        if jl:
            d = abs(AREAS.LEVEL_RANK[AREAS.LEVEL_IDS[jl - 1]] - plevel)
            pen += min(W["lvl_max"], W["lvl_step"] * max(0, d - 1))
        elif cand_level is not None and lvl >= 0:
            d = LEVEL.get(t.sen_rank[lvl], cand_level) - cand_level
            pen += min(W["sen_max"], W["sen_up"] * max(0.0, d) + W["sen_down"] * max(0.0, -d))
        jy = mi.yrs[p]
        short = None
        if jy >= 0 and prof.years is not None and jy - prof.years > W["years_grace"]:
            short = jy
            pen += min(W["years_max"], W["years_step"] * (jy - prof.years - W["years_grace"]))
        fr = snap.fresh[p]
        bonus = W["fresh3"] if fr >= since3 else W["fresh7"] if fr >= since7 else 0.0
        if fr < since_old:
            pen += W["old"]
        if snap.lang[p] == "und":
            pen += W["und"]
        at, akind = aterm(p) if aterm else (0.0, None)
        score = f + tb + at + bonus - pen
        ghost = bool(ghosts and ghosts[p])
        if ghost and score > 0:
            score *= W["ghost_mult"]
        matched.sort()
        missing.sort(key=lambda x: -w[x])  # rarest (highest IDF) first
        out.append({"pos": p, "id": snap.ids[p], "score": score, "fit": f, "title": tkind,
                    "matched": [x for _, _, x in matched], "matched_nice": matched_nice, "asked": asked, "missing": missing,
                    "missing_lang": miss_lang, "years_min": short, "ghost": ghost, "job_level": t.sen_rank[lvl] if lvl >= 0 else None,
                    "area_rel": akind, "job_area": _job_area(snap, p)})
    out.sort(key=lambda r: (-r["score"], r["pos"]))
    # one result per (company, title): the same ad repeated per city or re-posted counts once; at most
    # MAX_PER_COMPANY per company
    kept, seen_keys, per_co = [], set(), {}
    comp, text = snap.company, snap.text
    for r in out:
        p = r["pos"]
        key = (comp[p], _WORDS.sub(" ", text[p].split("\n", 1)[0]).strip())
        if key in seen_keys or per_co.get(comp[p], 0) >= MAX_PER_COMPANY:
            continue
        seen_keys.add(key)
        per_co[comp[p]] = per_co.get(comp[p], 0) + 1
        r["label"] = label(r["score"], W)
        kept.append(r)
    out = kept
    if limit:
        out = out[:limit]
    return len(cands), out


_WORDS = re.compile(r"[\W_]+")


def _job_area(snap, p):
    """The job's specialty (or area) id, or None."""
    sa = getattr(snap, "area", None)
    if sa is None or not sa[p]:
        return None
    sp = snap.spec[p]
    return AREAS.SPEC_IDS[sp - 1] if sp else AREAS.AREA_IDS[sa[p] - 1]


def label(score, W=None):
    W = W or WEIGHTS
    if score >= W["label_high"]:
        return "alto"
    if score >= W["label_mid"]:
        return "medio"
    return "bajo"
