"""Tests for /para-ti (CV matching): profile validation, the POST endpoint (limits, no body logging, CSP, escaping),
the compact skills index against a plain reference implementation, and parity of the JS port of
engine/skillmatch.py (tools/skillmatch.src.js) with Python (skipped when node is not installed).

Run from radar/web:  python -m unittest tests.test_match -v
"""
import glob
import http.client
import io
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unicodedata
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.dirname(HERE)
ENGINE = os.path.normpath(os.path.join(WEB, "..", "engine"))
sys.path.insert(0, WEB)
sys.path.insert(0, HERE)

import jobindex as J  # noqa: E402
import match as M  # noqa: E402
import queries as Q  # noqa: E402
import server as S  # noqa: E402
from test_web import SCHEMA, job  # noqa: E402

SEEN = datetime.now(timezone.utc)
TAXO = M.Taxo()
NODE = shutil.which("node")
REAL_DB = os.path.join(ENGINE, "data", "jobs.db")

SKILLS_SCHEMA = """CREATE TABLE job_skills (job_id TEXT PRIMARY KEY, skills TEXT, required TEXT, nice TEXT, titles TEXT,
 seniority TEXT, years_min INTEGER, checked_at TEXT, text_fp TEXT);"""


def mjob(i, title, company, scope="global", countries=(), workplace="remote", hours_ago=1, lang="en"):
    j = job(f"ashby:{company}:{i}", title, scope, countries, workplace=workplace, hours_ago=hours_ago,
            seen=SEEN.strftime("%Y-%m-%dT%H:%M:%SZ"))
    j["company_slug"] = company
    j["company_name"] = company.title()
    return j, lang


# (job, lang), job_skills (skills, required, nice, titles, seniority, years) or None (no row)
FIX = [
    (mjob(1, "Senior React Developer", "alpha"), (["react", "typescript", "css", "jest"], ["react", "typescript"],
                                                  ["jest"], ["frontend_developer"], "senior", 5)),
    (mjob(2, "Frontend Engineer", "beta"), (["react", "javascript", "html", "css"], ["javascript"], [],
                                           ["frontend_developer"], "mid", 3)),
    (mjob(3, "Backend Engineer (Go)", "gamma"), (["go", "kubernetes", "postgresql", "sql"],
                                                 ["go", "kubernetes"], [], ["backend_developer"], "senior", 6)),
    (mjob(4, "Data Analyst", "delta", lang="es"), (["sql", "excel", "powerbi"], ["sql"], [], ["data_analyst"],
                                                  None, 2)),
    (mjob(5, "Frontend Entwickler", "epsilon", lang="de"), (["react", "css", "lang_de"], ["react", "lang_de"], [],
                                                           ["frontend_developer"], None, None)),
    (mjob(6, "<script>alert(1)</script> React dev", "zeta"), (["react", "javascript"], ["react"], [],
                                                             ["frontend_developer"], "junior", 1)),
    (mjob(7, "Peru-only Frontend", "eta", scope="countries", countries=["PE"]),
     (["react", "css"], [], [], ["frontend_developer"], None, None)),
    (mjob(8, "US-only Frontend", "theta", scope="countries", countries=["US"]),
     (["react", "css"], [], [], ["frontend_developer"], None, None)),
    (mjob(9, "Nurse", "iota"), (["nursing", "patient_care"], ["nursing"], [], ["nurse"], None, None)),
    (mjob(10, "Frontend, no skills row", "kappa"), None),
    (mjob(11, "Onsite React", "lambda", workplace="onsite"), (["react"], ["react"], [], ["frontend_developer"],
                                                             None, None)),
    (mjob(12, "Undetected language React", "mu", lang="und"), (["react", "redux"], [], [], [], None, None)),
    (mjob(13, "Frontend dev (link only)", "nu"), ([], [], [], ["frontend_developer"], None, None)),
    # the same offer as alpha:1, flagged by the quality pass as a likely ghost (GHOSTS below)
    (mjob(14, "Senior React Developer", "xi"), (["react", "typescript", "css", "jest"], ["react", "typescript"],
                                                ["jest"], ["frontend_developer"], "senior", 5)),
]
GHOSTS = {"ashby:xi:14"}


def build_match_db(path, with_skills=True):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    if with_skills:
        con.executescript(SKILLS_SCHEMA)
    cols = list(FIX[0][0][0])
    for (j, lang), sk in FIX:
        con.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", [j[c] for c in cols])
        con.execute("INSERT INTO job_quality (job_id, lang, ghost, ghost_reasons, hidden) VALUES (?,?,?,'[]',0)",
                    (j["id"], lang, 1 if j["id"] in GHOSTS else 0))
        if with_skills and sk:
            skills, req, nice, titles, sen, yrs = sk
            con.execute("INSERT INTO job_skills (job_id, skills, required, nice, titles, seniority, years_min) "
                        "VALUES (?,?,?,?,?,?,?)", (j["id"], json.dumps(skills), json.dumps(req), json.dumps(nice),
                                                     json.dumps(titles), sen, yrs))
    con.commit()
    con.close()


def body(**kw):
    d = {"s": ["react", "typescript", "css"], "t": ["frontend_developer"], "n": "senior", "y": 6,
         "l": ["lang_es", "lang_en"], "p": "PE"}
    d.update(kw)
    return json.dumps(d).encode()


class MatchBase(unittest.TestCase):
    with_skills = True

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.db = os.path.join(cls.tmp, "m.db")
        build_match_db(cls.db, cls.with_skills)
        cls.ix = J.JobIndex(cls.db, log=lambda m: None, taxo=TAXO)
        cls.ix.build(now=SEEN)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def rank(self, **kw):
        prof = M.parse_profile(body(**kw), TAXO)
        s = self.ix.snap
        return M.rank(s, s.match, prof, J.JobIndex._ok_combos(s, prof.pais), now=SEEN)


# ------------------------------------------------------------------------------------------------ validation

class TestProfileValidation(unittest.TestCase):
    def ok(self, raw):
        return M.parse_profile(raw, TAXO)

    def bad(self, raw):
        with self.assertRaises(ValueError):
            M.parse_profile(raw, TAXO)

    def test_valid(self):
        p = self.ok(body())
        self.assertEqual([TAXO.skill_ids[x] for x in p.skills], ["react", "typescript", "css"])
        self.assertEqual(p.pais, "PE")
        self.assertEqual(p.pagina, 1)
        self.assertIsNone(self.ok(json.dumps({"s": []}).encode()).pais)

    def test_unknown_ids_and_keys(self):
        self.bad(body(s=["react", "no_such_skill"]))
        self.bad(body(t=["no_such_title"]))
        self.bad(body(s=["lang_en"]))          # languages go in "l"
        self.bad(body(l=["react"]))            # and only languages there
        self.bad(body(n="wizard"))
        self.bad(body(p="XX"))
        self.bad(body(m="lunar"))
        self.bad(body(f="1y"))
        self.bad(body(i="xx"))
        self.bad(body(extra=1))
        self.bad(body(s=["react", "react"]))   # duplicates

    def test_wrong_types(self):
        self.bad(body(s="react"))
        self.bad(body(s=[1, 2]))
        self.bad(body(y="6"))
        self.bad(body(y=True))
        self.bad(body(y=6.5))
        self.bad(body(y=-1))
        self.bad(body(y=61))
        self.bad(body(pg=0))
        self.bad(body(pg=5))
        self.bad(body(p=7))
        self.bad(b"[]")
        self.bad(b"not json")
        self.bad(b"\xff\xfe")
        self.bad(b"")

    def test_sizes(self):
        many = [s for s in TAXO.skill_ids if not s.startswith("lang_")]
        self.ok(body(s=many[:M.MAX_SKILLS]))
        self.bad(body(s=many[:M.MAX_SKILLS + 1]))
        self.bad(body(t=TAXO.title_ids[:M.MAX_TITLES + 1]))
        self.bad(b"{" + b" " * M.MAX_BODY + b"}")


# ------------------------------------------------------------------------------------------------ index + ranking

def reference_rank(db, prof, W):
    """A deliberately plain ranking: every job read from SQL, scored with dicts. Must agree with match.rank."""
    con = sqlite3.connect(db)
    rows = con.execute("SELECT j.id, j.company_slug, j.title, j.eligibility_scope, j.eligibility_countries, "
                       "j.workplace, COALESCE(j.posted_at, j.first_seen), q.lang, s.skills, s.required, s.nice, "
                       "s.titles, s.seniority, s.years_min, q.ghost FROM jobs j LEFT JOIN job_quality q ON q.job_id = j.id "
                       "LEFT JOIN job_skills s ON s.job_id = j.id WHERE j.is_open = 1").fetchall()
    con.close()
    t = TAXO
    n = len(rows)
    df = {}
    parsed = []
    for r in rows:
        sk = json.loads(r[8]) if r[8] else []
        for x in sk:
            if x in t.sid:
                df[x] = df.get(x, 0) + 1
        parsed.append(sk)

    def w(x):
        if t.is_lang[t.sid[x]]:
            return 0.0
        return min(W["idf_cap"], math.log(1 + n / df[x])) * (W["broad"] if t.broad[t.sid[x]] else 1.0)

    have = {t.skill_ids[x] for x in prof.skills}
    cred = {x: 1.0 for x in have}
    for x in prof.skills:
        for a in t.ancestors[x]:
            cred[t.skill_ids[a]] = max(cred.get(t.skill_ids[a], 0), W["implied"])
    for x in prof.skills:
        for c in t.children[x]:
            cred.setdefault(t.skill_ids[c], W["reverse"])
    langs = {t.skill_ids[x] for x in prof.langs}
    allowed = {x[5:] for x in langs} | {None, "und"}
    mine = {t.title_ids[x] for x in prof.titles}
    fams = {t.title_family[x] for x in prof.titles}
    out = []
    for r, sk in zip(rows, parsed):
        jid, co, title, scope, countries, wp, fresh, lang = r[:8]
        req = set(json.loads(r[9]) if r[9] else [])
        nice = set(json.loads(r[10]) if r[10] else [])
        titles = [x for x in (json.loads(r[11]) if r[11] else []) if x in t.tid]
        if not (scope == "global" or (prof.pais and prof.pais in json.loads(countries or "[]"))):
            continue
        if lang not in allowed:
            continue
        mult = {x: (W["req"] if x in req else W["nice"] if x in nice else W["other"]) for x in sk if x in t.sid}
        acc = sum(w(x) * cred.get(x, 0) * m for x, m in mult.items())
        tot = sum(w(x) * m for x, m in mult.items())
        if not acc and not (mine & set(titles)):
            continue
        fit = W["noskill_fit"] if tot <= 0 else (acc / tot) ** W["cov_exp"] * (1 - math.exp(-acc / W["ev_scale"])) ** W["ev_exp"]
        if not mine:
            tb = 0.0
        elif not titles:
            tb = -W["title_none"]
        elif mine & set(titles):
            tb = W["title_exact"]
        elif fams & {t.title_family[t.tid[x]] for x in titles}:
            tb = W["title_family"]
        else:
            tb = -W["title_other"]
        jr = sum(w(x) for x in sk if x in req and x in t.sid)
        miss = sum(w(x) * (1 - cred.get(x, 0)) for x in sk if x in req and x in t.sid)
        pen = W["missing_req"] * miss / jr if jr > 0 else 0.0
        pen += W["missing_lang"] * min(2, len([x for x in sk if x in req and x.startswith("lang_") and x not in langs]))
        if prof.seniority and r[12]:
            d = M.LEVEL[r[12]] - M.LEVEL[prof.seniority]
            pen += min(W["sen_max"], W["sen_up"] * max(0, d) + W["sen_down"] * max(0, -d))
        if r[13] is not None and prof.years is not None and r[13] - prof.years > W["years_grace"]:
            pen += min(W["years_max"], W["years_step"] * (r[13] - prof.years - W["years_grace"]))
        if lang == "und":
            pen += W["und"]
        since3 = Q.iso_utc(SEEN - timedelta(days=3))
        bonus = W["fresh3"] if fresh >= since3 else 0.0
        if fresh < Q.iso_utc(SEEN - timedelta(days=W["old_days"])):
            pen += W["old"]
        score = fit + tb + bonus - pen
        if r[14] and score > 0:
            score *= W["ghost_mult"]
        out.append((round(score, 6), jid))
    out.sort(key=lambda x: -x[0])
    return out


class TestIndexLayout(MatchBase):
    def test_layout_matches_db(self):
        s = self.ix.snap
        mi = s.match
        con = sqlite3.connect(self.db)
        rows = dict((r[0], r[1:]) for r in con.execute("SELECT job_id, skills, required, nice FROM job_skills"))
        con.close()
        self.assertEqual(len(mi.off), len(s.ids) + 1)
        for p, jid in enumerate(s.ids):
            got = [(TAXO.skill_ids[mi.sid[k]], mi.sst[k]) for k in range(mi.off[p], mi.off[p + 1])]
            if jid not in rows:
                self.assertEqual(got, [], jid)
                continue
            sk, req, nice = (json.loads(x) for x in rows[jid])
            self.assertEqual(got, [(x, 2 if x in req else 1 if x in nice else 0) for x in sk if x in TAXO.sid], jid)
            for x, st in got:  # the inverted index has the job under the same status
                self.assertIn(p, mi.post[TAXO.sid[x]][st])
        self.assertEqual(mi.sid.typecode, "H")
        self.assertEqual(mi.sst.typecode, "B")

    def test_ranking_agrees_with_reference(self):
        for kw in ({}, {"p": "US"}, {"p": "", "l": ["lang_en"]}, {"s": ["sql", "excel"], "t": ["data_analyst"], "n": "mid",
                    "y": 1, "l": ["lang_es"]}, {"s": ["postgresql"], "t": [], "n": "", "y": None},
                   {"l": ["lang_en", "lang_de"], "n": "junior", "y": 0}):
            prof = M.parse_profile(body(**kw), TAXO)
            s = self.ix.snap
            _, got = M.rank(s, s.match, prof, J.JobIndex._ok_combos(s, prof.pais), now=SEEN)
            ref = reference_rank(self.db, prof, M.WEIGHTS)
            self.assertEqual([(round(r["score"], 4), r["id"]) for r in got],
                             [(round(sc, 4), jid) for sc, jid in ref], kw)

    def test_hard_filters_and_explanation(self):
        _, res = self.rank()
        ids = [r["id"].split(":")[1] for r in res]
        self.assertIn("eta", ids)            # Peru-only, applying from PE
        self.assertNotIn("theta", ids)       # US-only
        self.assertNotIn("epsilon", ids)     # German ad, visitor reads es/en
        self.assertIn("mu", ids)             # undetected language is kept
        self.assertNotIn("kappa", ids)       # no job_skills row: nothing known about it
        self.assertIn("nu", ids)             # no skills, but the same title
        self.assertNotIn("iota", ids)        # nothing in common
        top = [r for r in res if r["id"] == "ashby:alpha:1"][0]
        self.assertLess(res.index(top), 2)
        self.assertEqual(top["title"], "exact")
        self.assertEqual({TAXO.skill_ids[x] for x in top["matched"]}, {"react", "typescript", "css"})
        _, res = self.rank(m="presencial")
        self.assertEqual([r["id"] for r in res], ["ashby:lambda:11"])
        _, res = self.rank(l=["lang_es", "lang_en", "lang_de"])
        de = [r for r in res if r["id"] == "ashby:epsilon:5"][0]
        self.assertEqual(de["missing_lang"], [])
        _, res = self.rank(s=["go"], t=[], n="", y=None)
        go = [r for r in res if r["id"] == "ashby:gamma:3"][0]
        self.assertEqual([TAXO.skill_ids[x] for x in go["missing"]], ["kubernetes"])

    def test_ghost_never_leads(self):
        _, res = self.rank()
        ids = [r["id"] for r in res]
        self.assertLess(ids.index("ashby:alpha:1"), ids.index("ashby:xi:14"))
        g = res[ids.index("ashby:xi:14")]
        self.assertTrue(g["ghost"])
        twin = res[ids.index("ashby:alpha:1")]
        self.assertAlmostEqual(g["score"], twin["score"] * M.WEIGHTS["ghost_mult"], places=6)
        self.assertEqual(list(self.ix.snap.ghost)[self.ix.snap.ids.index("ashby:xi:14")], 1)

    def test_missing_lists_specific_requirements_only(self):
        prof = M.parse_profile(body(s=["react"], t=[], n="", y=None), TAXO)
        s = self.ix.snap
        _, res = M.rank(s, s.match, prof, J.JobIndex._ok_combos(s, prof.pais), now=SEEN)
        for r in res:
            self.assertFalse(any(TAXO.broad[x] for x in r["missing"]))
            self.assertEqual(r["missing"], sorted(r["missing"], key=lambda x: -s.match.w[x]))

    def test_memory_is_small(self):
        mi = self.ix.snap.match
        self.assertLess(mi.nbytes(), 400_000)  # fixed per-skill posting headers dominate at this size

    def test_cache_round_trip(self):
        p = os.path.join(self.tmp, "c", "idx.pickle")
        ix = J.JobIndex(self.db, log=lambda m: None, taxo=TAXO, cache_path=p)
        ix.build(now=SEEN)
        ix.save_cache(ix.snap)
        warm = J.JobIndex(self.db, log=lambda m: None, taxo=TAXO, cache_path=p)
        self.assertTrue(warm.load_cache())
        self.assertIs(warm.snap.match.taxo, TAXO)
        self.assertEqual(list(warm.snap.match.sid), list(ix.snap.match.sid))
        other = J.JobIndex(self.db, log=lambda m: None, taxo=None, cache_path=p)
        self.assertTrue(other.load_cache())
        self.assertIsNone(other.snap.match)   # no taxonomy here: matching off, search still served


class TestNoSkillsTable(MatchBase):
    with_skills = False

    def test_index_without_job_skills(self):
        self.assertIsNotNone(self.ix.snap)
        self.assertIsNone(self.ix.snap.match)
        self.assertEqual(len(self.ix.snap.ids), len(FIX))


# ------------------------------------------------------------------------------------------------ HTTP

class TestHttpParaTi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.db = os.path.join(cls.tmp, "m.db")
        build_match_db(cls.db)
        cls.srv = S.make_server(cls.db, "127.0.0.1", 0, S.Auth("", ""), 1000, index="sync")
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, path, method="GET", data=None, headers=None, conn=None):
        c = conn or http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=data, headers=headers or {})
        r = c.getresponse()
        text = r.read().decode("utf-8", "replace")
        if conn is None:
            c.close()
        return r, text

    def post(self, data, ctype="application/json", conn=None):
        return self.req("/api/para-ti", "POST", data, {"Content-Type": ctype}, conn)

    def test_results_fragment_escaped(self):
        r, text = self.post(body())
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        self.assertEqual(r.getheader("X-Robots-Tag"), "noindex")
        self.assertIn('class="cat pt-cat"', text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", text)
        self.assertNotIn("<script>alert(1)", text)
        self.assertNotIn("<script", text)
        self.assertIn("Coinciden", text)
        self.assertIn("Encaje", text)
        self.assertNotIn("—", text)

    def test_validation_errors(self):
        self.assertEqual(self.post(body(s=["nope"]))[0].status, 400)
        self.assertEqual(self.post(b'{"s": "react"}')[0].status, 400)
        self.assertEqual(self.post(b"{" + b" " * (M.MAX_BODY + 10) + b"}")[0].status, 413)
        self.assertEqual(self.post(body(), ctype="text/plain")[0].status, 415)
        self.assertEqual(self.post(body(), ctype="application/x-www-form-urlencoded")[0].status, 415)
        self.assertEqual(self.req("/api/para-ti")[0].status, 405)
        self.assertEqual(self.req("/", "POST", b"x", {"Content-Type": "application/json"})[0].status, 405)
        r, text = self.post(body(s=["nope"]))
        self.assertNotIn("nope", text)       # never echoed

    def test_body_never_logged(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.post(body(s=["kubernetes", "react"], t=["frontend_developer"]))
            self.post(body(s=["kubernetes", "zzz_bad"]))
            self.post(b"{broken kubernetes")
        log = err.getvalue()
        self.assertIn("/api/para-ti", log)
        for secret in ("kubernetes", "frontend_developer", "lang_es", "zzz_bad", "senior", "PE"):
            self.assertNotIn(secret, log)

    def test_csp_per_page(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        r, text = self.req("/para-ti", conn=c)
        self.assertEqual(r.status, 200)
        import render as R
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("worker-src 'self'", csp)
        # with OCR installed, only 'wasm-unsafe-eval' is added (WebAssembly compile; eval stays blocked)
        self.assertEqual("script-src 'self' 'wasm-unsafe-eval';" in csp, bool(R.OCR_DIR))
        self.assertNotIn("unsafe", csp.replace("'wasm-unsafe-eval'", ""))
        self.assertIn("Tu CV no sale de tu computadora", text)
        self.assertIn(f'data-read="{R.CVREAD_JS}"', text)
        self.assertIn("hasta 10 MB", text)
        self.assertIn('accept=".pdf,.docx,.docm,.doc,.odt,.rtf,.txt,', text)
        self.assertEqual("image/webp" in text and 'data-ocr="/static/ocr/"' in text, bool(R.OCR_DIR))
        self.assertIn("<noscript>", text)
        self.assertNotIn("clasificación ESCO", text)  # attribution lives on /creditos and the FAQ
        self.assertNotIn("—", text)
        r, _ = self.req("/", conn=c)      # same kept-alive connection: back to the strict policy
        self.assertNotIn("worker-src", r.getheader("Content-Security-Policy"))
        self.assertNotIn("unsafe", r.getheader("Content-Security-Policy"))
        c.close()
        r, _ = self.req("/api/stats")
        self.assertNotIn("worker-src", r.getheader("Content-Security-Policy"))

    def test_static_assets(self):
        import render as R
        for path, ctype in ((R.MATCH_JSON, "application/json"), ("/static/" + R.SKILLMATCH_JS, "text/javascript"),
                            ("/static/" + R.PARATI_JS, "text/javascript"), (R.PDF_JS, "text/javascript"),
                            (R.PDF_WORKER, "text/javascript"), ("/static/pdfjs/LICENSE.txt", "text/plain")):
            r, _ = self.req(path)
            self.assertEqual(r.status, 200, path)
            self.assertTrue(r.getheader("Content-Type").startswith(ctype), path)
        self.assertEqual(self.req("/static/atlas/manifest.json")[0].status, 404)
        r, _ = self.req("/static/" + R.CVREAD_JS.split("/static/", 1)[1])
        self.assertEqual(r.status, 200)
        self.assertNotIn("unsafe", r.getheader("Content-Security-Policy"))

    def test_ocr_assets(self):
        import render as R
        if not R.OCR_DIR:
            self.assertEqual(self.req("/static/ocr/worker.min.js")[0].status, 404)
            return
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        for name in R.OCR_FILES:
            r, _ = self.req("/static/ocr/" + name, conn=c)
            self.assertEqual(r.status, 200, name)
            if name.endswith(".js"):   # the OCR worker's own policy allows compiling WebAssembly, nothing more
                self.assertTrue(r.getheader("Content-Type").startswith("text/javascript"), name)
                self.assertIn("script-src 'self' 'wasm-unsafe-eval';", r.getheader("Content-Security-Policy"))
            else:   # gzip bytes for the worker to inflate itself, never a Content-Encoding
                self.assertEqual(r.getheader("Content-Type"), "application/gzip", name)
                self.assertIsNone(r.getheader("Content-Encoding"), name)
        r, _ = self.req("/", conn=c)      # the next response on the same connection is strict again
        self.assertNotIn("unsafe", r.getheader("Content-Security-Policy"))
        c.close()
        self.assertEqual(self.req("/static/ocr/README.md")[0].status, 404)
        self.assertEqual(self.req("/static/ocr/LICENSE-tesseract.js.md")[0].status, 200)
        _, cred = self.req("/creditos")
        self.assertIn("tesseract.js", cred)
        self.assertIn('href="/static/ocr/LICENSE-tesseract-core.txt"', cred)

    def test_nav_credits_and_home_cta(self):
        _, home = self.req("/")
        self.assertIn('href="/para-ti">Para ti</a>', home)
        self.assertIn("¿Tienes tu CV? Encuentra las ofertas que encajan contigo", home)
        _, cred = self.req("/creditos")
        self.assertIn("clasificación ESCO de la Comisión Europea", cred)
        self.assertIn("CC BY 4.0", cred)
        self.assertIn("pdf.js", cred)


# ------------------------------------------------------------------------------------------------ JS parity

@unittest.skipUnless(NODE, "node not installed")
class TestJsParity(unittest.TestCase):
    """The JS port gives exactly the Python result: 8 CVs, ~200 eval job ads from the local DB (when present) and
    a tokenizer / fold sweep over every assigned code point below U+3000."""

    def run_js(self, cases):
        js = glob.glob(os.path.join(WEB, "static", "skillmatch.*.js"))[0]
        tx = glob.glob(os.path.join(WEB, "static", "match.*.json"))[0]
        d = tempfile.mkdtemp()
        try:
            cp, op = os.path.join(d, "c.json"), os.path.join(d, "o.json")
            with open(cp, "w", encoding="utf-8") as fh:
                json.dump(cases, fh, ensure_ascii=False)
            subprocess.run([NODE, os.path.join(HERE, "match_parity.js"), js, tx, cp, op], check=True, timeout=300)
            with open(op, encoding="utf-8") as fh:
                return json.load(fh)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, ENGINE)
        import skillmatch
        cls.SM = skillmatch
        cls.tax = skillmatch.load()

    def test_taxonomy_version_matches_engine(self):
        tx = glob.glob(os.path.join(WEB, "static", "match.*.json"))
        self.assertEqual(len(tx), 1)
        with open(tx[0], encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["version"], self.tax.version, "run python tools/build_match.py")
        self.assertEqual(TAXO.version, self.tax.version)

    def test_cvs_and_jobs(self):
        cases, want = [], []
        for p in sorted(glob.glob(os.path.join(ENGINE, "tests", "skills_eval", "cvs", "*.txt"))):
            with open(p, encoding="utf-8") as fh:
                t = fh.read()
            r = self.SM.extract_profile(t, self.tax)
            r["skills"] = [list(x) for x in r["skills"].items()]
            cases.append({"kind": "cv", "text": t})
            want.append(r)
        self.assertEqual(len(cases), 8)
        if os.path.exists(REAL_DB):
            with open(os.path.join(ENGINE, "tests", "skills_eval", "eval_set.json"), encoding="utf-8") as fh:
                ev = json.load(fh)
            ids = [j["id"] for j in (ev["jobs"] if isinstance(ev, dict) else ev)][:200]
            con = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
            rows = con.execute("SELECT id, title, description_text FROM jobs WHERE id IN (%s)" % ",".join("?" * len(ids)),
                               ids).fetchall()
            con.close()
            for _, title, desc in rows:
                r = self.SM.extract(title, desc, self.tax)
                r["skills"] = [list(x) for x in r["skills"].items()]
                cases.append({"kind": "job", "title": title, "description": desc})
                want.append(r)
        got = self.run_js(cases)
        bad = [i for i, (a, b) in enumerate(zip(want, got)) if json.loads(json.dumps(a)) != b]
        self.assertEqual(bad, [], f"{len(bad)} of {len(cases)} differ")
        print(f"\n  JS parity: {len(cases)} texts identical ({len(cases) - 8} job ads)", file=sys.stderr)

    def test_areas(self):
        """engine/areamatch.py and its JS port agree on every eval title (with the job's skills when the DB is here),
        on tricky synthetic titles and on the CV area profile of the 8 eval CVs."""
        import areamatch
        ar = areamatch.load()
        cat = areamatch.default_skill_cat()
        rows = []
        for name in ("tuning", "heldout", "heldout2"):
            with open(os.path.join(ENGINE, "tests", "area_eval", name + ".json"), encoding="utf-8") as fh:
                rows += json.load(fh)
        skills = {}
        if os.path.exists(REAL_DB):
            con = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
            ids = [r["id"] for r in rows]
            for jid, sk in con.execute("SELECT job_id, skills FROM job_skills WHERE job_id IN (%s)" % ",".join("?" * len(ids)), ids):
                skills[jid] = json.loads(sk or "[]")
            con.close()
        extra = [("Vendedor.a Campaña", "Tienda"), ("Engineer", ""), ("ENFERMERO/A", None), ("Ingeniero II", "R&D"),
                 ("Banco de Talentos", "People"), ("Software Engineer III", ""), ("ÁREA (RR. HH.) – Jefa", "Personas"),
                 ("constructor __proto__ toString", "hasOwnProperty"), ("", ""), ("Senior Staff ML Engineer, LLMs", "AI")]
        cases, want = [], []
        for r in rows:
            sk = skills.get(r["id"], [])
            cases.append({"kind": "area", "title": r["title"], "department": r["department"], "skills": sk})
            want.append(areamatch.classify(r["title"], r["department"], sk, ar=ar, skill_cat=cat))
        for t, d in extra:
            for sk in ([], ["python", "django", "postgresql", "docker", "react"]):
                cases.append({"kind": "area", "title": t, "department": d, "skills": sk})
                want.append(areamatch.classify(t, d, sk, ar=ar, skill_cat=cat))
        for p in sorted(glob.glob(os.path.join(ENGINE, "tests", "skills_eval", "cvs", "*.txt"))):
            with open(p, encoding="utf-8") as fh:
                t = fh.read()
            prof = self.SM.extract_profile(t, self.tax)
            sk = list(prof["skills"])
            cases.append({"kind": "areaprofile", "text": t, "skills": sk, "seniority": prof["seniority"]})
            want.append(areamatch.profile(t, sk, prof["seniority"], ar=ar, skill_cat=cat))
        got = self.run_js(cases)
        bad = [i for i, (a, b) in enumerate(zip(want, got)) if json.loads(json.dumps(a)) != b]
        self.assertEqual(bad, [], f"{len(bad)} of {len(cases)} differ, first: {cases[bad[0]] if bad else None}")
        with open(glob.glob(os.path.join(WEB, "static", "match.*.json"))[0], encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["areas"]["version"], ar.version, "run python tools/build_match.py")

    def test_tokenizer_and_fold_sweep(self):
        cps = [c for c in range(0x20, 0x3000) if unicodedata.category(chr(c)) != "Cn"]
        cases, want = [], []
        for k in range(0, len(cps), 3000):
            chunk = cps[k:k + 3000]
            s = " ".join(chr(c) for c in chunk) + " x" + "".join(chr(c) for c in chunk[:300]) + " l'anglais C++ .NET"
            cases += [{"kind": "tok", "text": s}, {"kind": "fold", "text": "".join(chr(c) for c in chunk)}]
            want += [[[t[0], t[1], t[4]] for t in self.SM.tokenize(s)], self.SM.fold("".join(chr(c) for c in chunk))]
        self.assertEqual(self.run_js(cases), want)


if __name__ == "__main__":
    unittest.main()
