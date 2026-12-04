"""Functional area (area + specialty) and level of a job, by rules (no AI, no network, stdlib only).

Data: engine/skills/areas.json (taxonomy, phrase lists, adjacency, level words). JS port: web/tools/skillmatch.src.js
(SkillMatch.loadAreas / classifyArea / areaProfile), fed the same compiled data (compile_data(), written into
static/match.<hash>.json by web/tools/build_match.py), checked for parity in web/tests/test_match.py.

ALGORITHM (port 1:1)

1. Text -> tokens with skillmatch.tokenize (NFC first): folded token, original surface, brk (0 soft gap, >0 a comma,
   newline or other hard punctuation before the token).
2. Patterns: a phrase is a list of token specs: "x" (folded token must equal x, or equal x + "s" when it has >= 5
   characters, or x + "es" with >= 6: plural fallback), "x*" (folded token starts with x), "=X" (original surface equals
   X exactly). Patterns are numbered in data order (compile_data). Candidates at token i: patterns whose first spec is
   the folded token (or the token minus a final "s" / "es" under the plural rule), whose first spec is a prefix with the
   same first 3 characters, or (for "=X") whose surface is X. Each candidate is tried in pattern order; a pattern matches
   when every later token has brk == 0; the LONGEST match wins (ties: the lowest pattern number). The scan emits it and
   continues after it, else moves to i + 1.
0. Before tokenising, a gender ending glued with a dot is cut off ("Vendedor.a" -> "Vendedor "), see GENDER_DOT.
3. Area patterns carry (target, weight): terms weigh 2, weak terms 1, void 0 (consume only), veto 0 (consume + no
   fallback). Title matches add weight to their target, department matches add weight x dept_weight; when the title
   found an area, department matches only count for areas the title found (a tiebreaker, never a new area).
   Ties on the total go to the higher title-only score. Area score = sum
   over its targets (area-level and specialty-level). The best area is the highest score > 0 (ties: the area of the
   earliest title match, then the earliest department match, then the area order). The specialty is the best-scored
   specialty of that area (ties: earliest match); none when only area-level phrases fired.
4. Fallback when neither title nor department gives an area and no veto fired: the job's skills (ids in their stored
   order, only those whose category maps in skill_cats; the first `top`). The area with the most votes wins when it has
   >= min_votes and >= min_share of the votes; its specialty needs spec_min_votes and spec_min_share of the area votes.
5. Level from the TITLE only: the level patterns (kinds dir, ger, jef, pra, sen, jun, mid, ana; "-" consumes) are
   scanned the same way; the first kind of level_order present decides (level_of_kind). Nothing found -> None.
6. CV profile (profile()): every short line (<= 8 tokens) is classified as a title; lines are taken in order and the
   first `PROFILE_LINES` lines with an area (score >= 2) vote, the first one weighing most. The level comes from the
   first such line, else from skillmatch's seniority. Skills add a weak vote (fallback rules). The result is a list of
   up to PROFILE_MAX targets with weights in 0..1, most likely first.

Text is untrusted: it is only tokenised and looked up in fixed tables.
"""
import hashlib
import json
import math
import os
import re
import unicodedata

import skillmatch

HERE = os.path.dirname(os.path.abspath(__file__))
AREAS_FILE = os.path.join(HERE, "skills", "areas.json")
CODE_VERSION = "2"   # bump when the algorithm changes (the data hash covers areas.json)
PROFILE_LINES = 3
PROFILE_MAX = 6
PROFILE_LINE_WEIGHTS = (1.0, 0.6, 0.4)


def _norm_spec(part):
    """One written token spec -> list of compiled specs (a plain word may tokenise into several tokens)."""
    if part.startswith("="):
        return ["=" + part[1:]]
    if part.endswith("*") and len(part) > 1:
        return [skillmatch.fold(part[:-1]) + "*"]
    return skillmatch.phrase_tokens(part)


def compile_phrase(phrase):
    out = []
    for part in phrase.split():
        out += _norm_spec(part)
    return out


def compile_data(raw):
    """areas.json -> the compiled, JSON-ready structure both ports read (patterns pre-tokenised)."""
    areas = [a["id"] for a in raw["areas"]]
    specs = []
    for a in raw["areas"]:
        for s in a["specs"]:
            specs.append(a["id"] + "." + s["id"])
    valid = set(areas) | set(specs)
    pats = []

    def add(phrases, target, weight, kind):
        for ph in phrases:
            toks = compile_phrase(ph)
            if toks:
                pats.append([toks, target, weight, kind])

    for t, phs in raw["terms"].items():
        if t not in valid:
            raise ValueError("unknown target " + t)
        add(phs, t, 2, "")
    for t, phs in raw["weak"].items():
        if t not in valid:
            raise ValueError("unknown target " + t)
        add(phs, t, 1, "")
    add(raw.get("void", []), None, 0, "void")
    add(raw.get("veto", []), None, 0, "veto")
    lpats = []
    for kind, phs in raw["level_terms"].items():
        for ph in phs:
            toks = compile_phrase(ph)
            if toks:
                lpats.append([toks, kind, 0, ""])
    related = {}
    for k, vs in raw.get("related", {}).items():
        for v in vs:
            if k not in valid or v not in valid:
                raise ValueError("unknown related target %s / %s" % (k, v))
            related.setdefault(k, [])
            related.setdefault(v, [])
            if v not in related[k]:
                related[k].append(v)
            if k not in related[v]:
                related[v].append(k)
    for sc, t in raw["skill_cats"].items():
        if t not in valid:
            raise ValueError("unknown skill_cats target " + t)
    body = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    version = CODE_VERSION + "-" + hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]
    return {
        "version": version,
        "areas": [{"id": a["id"], "es": a["es"], "specs": [{"id": a["id"] + "." + s["id"], "es": s["es"]} for s in a["specs"]]}
                  for a in raw["areas"]],
        "levels": raw["levels"],
        "dept_weight": raw["dept_weight"],
        "patterns": pats,
        "level_patterns": lpats,
        "level_order": raw["level_order"],
        "level_of_kind": raw["level_of_kind"],
        "level_from_seniority": raw["level_from_seniority"],
        "skill_cats": raw["skill_cats"],
        "skill_fallback": raw["skill_fallback"],
        "related": {k: related[k] for k in sorted(related)},
    }


class PatternSet:
    def __init__(self, pats):
        self.pats = pats
        self.lit, self.pre, self.cs = {}, {}, {}
        for pi, (toks, _t, _w, _k) in enumerate(pats):
            first = toks[0]
            if first.startswith("="):
                self.cs.setdefault(first[1:], []).append(pi)
            elif first.endswith("*"):
                self.pre.setdefault(first[:3], []).append((first[:-1], pi))
            else:
                self.lit.setdefault(first, []).append(pi)


def _tok_ok(spec, tok):
    """tok = (folded, original, ...)."""
    if spec.startswith("="):
        return tok[1] == spec[1:]
    f = tok[0]
    if spec.endswith("*"):
        return f.startswith(spec[:-1])
    if f == spec:
        return True
    n = len(f)
    if n >= 5 and f.endswith("s") and f[:-1] == spec:
        return True
    return n >= 6 and f.endswith("es") and f[:-2] == spec


def scan(ps, toks):
    """Longest-match scan -> [(start, end, pattern index)]."""
    out = []
    n = len(toks)
    i = 0
    while i < n:
        f = toks[i][0]
        cands = set(ps.lit.get(f, ()))
        if len(f) >= 5 and f.endswith("s"):
            cands.update(ps.lit.get(f[:-1], ()))
            if len(f) >= 6 and f.endswith("es"):
                cands.update(ps.lit.get(f[:-2], ()))
        for pre, pi in ps.pre.get(f[:3], ()):
            if f.startswith(pre):
                cands.add(pi)
        cands.update(ps.cs.get(toks[i][1], ()))
        best, best_len = None, 0
        for pi in sorted(cands):
            spec = ps.pats[pi][0]
            L = len(spec)
            if L <= best_len or i + L > n:
                continue
            ok = True
            for k in range(L):
                t = toks[i + k]
                if (k > 0 and t[4] > 0) or not _tok_ok(spec[k], t):
                    ok = False
                    break
            if ok:
                best, best_len = pi, L
        if best is None:
            i += 1
        else:
            out.append((i, i + best_len, best))
            i += best_len
    return out


class Areas:
    """Loaded, compiled areas data. Load once (load()) and reuse."""

    def __init__(self, data):
        self.data = data
        self.version = data["version"]
        self.area_ids = [a["id"] for a in data["areas"]]
        self.spec_ids = [s["id"] for a in data["areas"] for s in a["specs"]]
        self.area_label = {a["id"]: a["es"] for a in data["areas"]}
        self.spec_label = {s["id"]: s["es"] for a in data["areas"] for s in a["specs"]}
        self.level_ids = [lv["id"] for lv in data["levels"]]
        self.level_label = {lv["id"]: lv["es"] for lv in data["levels"]}
        self.area_rank = {a: i for i, a in enumerate(self.area_ids)}
        self.ps = PatternSet(data["patterns"])
        self.lps = PatternSet(data["level_patterns"])
        self.dept_weight = data["dept_weight"]
        self.level_order = data["level_order"]
        self.level_of_kind = data["level_of_kind"]
        self.level_from_seniority = data["level_from_seniority"]
        self.skill_cats = data["skill_cats"]
        self.fb = data["skill_fallback"]
        self.related = data["related"]


_DEFAULT = None


def load(path=AREAS_FILE):
    global _DEFAULT
    if path == AREAS_FILE and _DEFAULT is not None:
        return _DEFAULT
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    a = Areas(compile_data(raw))
    if path == AREAS_FILE:
        _DEFAULT = a
    return a


# "Vendedor.a", "Analista.o": a gender ending glued with a dot would make one token ("vendedor.a"); cut it off.
# JS: /(?<=\p{L})\.(?:as?|os?)(?![\p{L}\p{N}])/gu
GENDER_DOT = re.compile(r"(?<=[^\W\d_])\.(?:as?|os?)(?![^\W_])")


def _tokens(text):
    return skillmatch.tokenize(GENDER_DOT.sub(" ", unicodedata.normalize("NFC", text or "")))


def _area_of(target):
    return target.split(".", 1)[0]


def score_text(ar, toks, factor, scores, first, order, veto, only=None):
    """Add the area matches of toks into scores {target: weight}; first {area: order of its first match}.
    only: a set of areas; matches of other areas are ignored (the department only breaks ties between title areas)."""
    for a, b, pi in scan(ar.ps, toks):
        _t, target, w, kind = ar.ps.pats[pi]
        if kind == "veto":
            veto[0] = True
            continue
        if target is None or not w:
            continue
        if only is not None and _area_of(target) not in only:
            continue
        scores[target] = scores.get(target, 0.0) + w * factor
        area = _area_of(target)
        if area not in first:
            first[area] = order[0]
        if target not in first:
            first[target] = order[0]
        order[0] += 1


def decide(ar, scores, first, title_tot=None):
    """(area, spec, area score) from target scores. title_tot {area: title-only score} breaks ties first."""
    if not scores:
        return None, None, 0.0
    tot = {}
    for t, w in scores.items():
        a = _area_of(t)
        tot[a] = tot.get(a, 0.0) + w
    tt = title_tot or {}
    area = min(tot, key=lambda a: (-tot[a], -tt.get(a, 0.0), first.get(a, 1 << 30), ar.area_rank[a]))
    if tot[area] <= 0:
        return None, None, 0.0
    specs = [t for t in scores if "." in t and _area_of(t) == area and scores[t] > 0]
    spec = min(specs, key=lambda t: (-scores[t], first.get(t, 1 << 30))) if specs else None
    return area, spec, tot[area]


def skills_vote(ar, skills, skill_cat):
    """(area, spec) from skill ids (fallback, step 4), or (None, None)."""
    fb = ar.fb
    targets = []
    for s in skills or ():
        t = ar.skill_cats.get(skill_cat.get(s, ""))
        if t:
            targets.append(t)
            if len(targets) >= fb["top"]:
                break
    if not targets:
        return None, None
    votes = {}
    for t in targets:
        a = _area_of(t)
        votes[a] = votes.get(a, 0) + 1
    area = min(votes, key=lambda a: (-votes[a], targets.index(next(t for t in targets if _area_of(t) == a))))
    n = votes[area]
    if n < fb["min_votes"] or n < fb["min_share"] * len(targets):
        return None, None
    sv = {}
    for t in targets:
        if "." in t and _area_of(t) == area:
            sv[t] = sv.get(t, 0) + 1
    spec = None
    if sv:
        spec = min(sv, key=lambda t: (-sv[t], targets.index(t)))
        if sv[spec] < fb["spec_min_votes"] or sv[spec] < fb["spec_min_share"] * n:
            spec = None
    return area, spec


def level_of(ar, toks):
    kinds = set()
    for a, b, pi in scan(ar.lps, toks):
        kinds.add(ar.lps.pats[pi][1])
    for k in ar.level_order:
        if k in kinds:
            return ar.level_of_kind[k]
    return None


def classify(title, department=None, skills=None, ar=None, skill_cat=None):
    """{"area", "spec", "level", "src"} for one job. src: "title" | "dept" | "skills" | None (how the area was found).
    skills: the job's skill ids (job_skills.skills, most mentioned first); skill_cat: {skill id: category}."""
    ar = ar or load()
    ttoks = _tokens(title)
    scores, first, order, veto = {}, {}, [0], [False]
    score_text(ar, ttoks, 1.0, scores, first, order, veto)
    src = "title" if scores else None
    if department and not veto[0]:
        had = bool(scores)
        title_tot = {}
        for t, w in scores.items():
            title_tot[_area_of(t)] = title_tot.get(_area_of(t), 0.0) + w
        only = set(title_tot) if had else None
        score_text(ar, _tokens(department), ar.dept_weight, scores, first, order, veto, only)
        if not had and scores:
            src = "dept"
    area, spec, _ = decide(ar, scores, first, title_tot if department and not veto[0] else None)
    if area is None:
        src = None
        if not veto[0] and skills:
            area, spec = skills_vote(ar, skills, skill_cat if skill_cat is not None else default_skill_cat())
            if area:
                src = "skills"
    return {"area": area, "spec": spec, "level": level_of(ar, ttoks), "src": src}


_SKILL_CAT = None


def default_skill_cat():
    global _SKILL_CAT
    if _SKILL_CAT is None:
        tax = skillmatch.load()
        _SKILL_CAT = {it["id"]: it.get("cat") or "" for it in tax.skill_items}
    return _SKILL_CAT


def profile(text, skills=None, seniority=None, ar=None, skill_cat=None):
    """A CV (plain text) -> {"areas": [[target, weight], ...], "level": id | None}. targets are specialty ids
    ("operaciones.logistica") or area ids; weights in 0..1, most likely first (see module docstring, step 6)."""
    ar = ar or load()
    text = unicodedata.normalize("NFC", text or "")
    acc, order = {}, []
    level = None
    used = 0
    for line in text.split("\n"):
        lt = _tokens(line)
        if not 0 < len(lt) <= 8:
            continue
        scores, first, o, veto = {}, {}, [0], [False]
        score_text(ar, lt, 1.0, scores, first, o, veto)
        area, spec, sc = decide(ar, scores, first)
        if area is None or sc < 2:
            continue
        w = PROFILE_LINE_WEIGHTS[used]
        if used == 0:
            level = level_of(ar, lt)
        t = spec or area
        if t not in acc:
            order.append(t)
        acc[t] = acc.get(t, 0.0) + w
        used += 1
        if used >= PROFILE_LINES:
            break
    if skills:
        a, s = skills_vote(ar, skills, skill_cat if skill_cat is not None else default_skill_cat())
        if a:
            t = s or a
            if t not in acc:
                order.append(t)
            acc[t] = acc.get(t, 0.0) + 0.5
    if level is None and seniority:
        level = ar.level_from_seniority.get(seniority)
    if not acc:
        return {"areas": [], "level": level}
    top = max(acc.values())
    items = sorted(order, key=lambda t: (-acc[t], order.index(t)))[:PROFILE_MAX]
    return {"areas": [[t, math.floor(acc[t] / top * 100 + 0.5) / 100] for t in items], "level": level}
