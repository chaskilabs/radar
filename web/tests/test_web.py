"""Tests for radar web. Run from radar/web:  python -m unittest discover -s tests -v

Uses a small fixture DB created in a temp dir (never the real engine DB).
"""
import base64
import http.client
import os
import re
import json
import time
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import queries as Q  # noqa: E402
import render as R  # noqa: E402
import server as S  # noqa: E402

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
# last_seen follows the real clock: the web hides jobs not seen for 72 h, and the HTTP tests run "now"
SEEN = datetime.now(timezone.utc)

SCHEMA = """
CREATE TABLE jobs (id TEXT PRIMARY KEY, source TEXT NOT NULL, company_slug TEXT NOT NULL, company_name TEXT,
 title TEXT, department TEXT, employment_type TEXT, url TEXT, apply_url TEXT, posted_at TEXT, updated_at TEXT,
 workplace TEXT, location_raw TEXT, description_text TEXT, salary_min REAL, salary_max REAL, salary_currency TEXT,
 salary_period TEXT, eligibility_scope TEXT, eligibility_countries TEXT, eligibility_regions TEXT, timezones TEXT,
 evidence TEXT, needs_review INTEGER, distribution TEXT, source_label TEXT, canonical_url TEXT, dedupe_key TEXT,
 first_seen TEXT, last_seen TEXT, is_open INTEGER DEFAULT 1);
CREATE TABLE job_quality (job_id TEXT PRIMARY KEY, lang TEXT, scam_score INTEGER, scam_reasons TEXT, ghost INTEGER,
 ghost_reasons TEXT, hidden INTEGER, checked_at TEXT, text_fp TEXT);
CREATE TABLE companies (ats TEXT NOT NULL, slug TEXT NOT NULL, status TEXT NOT NULL, checked_at TEXT,
 http_status INTEGER, yc_slug TEXT, name TEXT, board_name TEXT, website TEXT, jobs_count INTEGER,
 last_crawled_at TEXT, crawl_status TEXT, PRIMARY KEY (ats, slug));
"""


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def job(id_, title, scope, countries=(), regions=(), workplace="remote", hours_ago=1, source="ashby",
        evidence="Remote", desc="Plain description.", sal=None, period=None, open_=1, review=0,
        distribution="full", url=None, loc="Remote", seen=None):
    t = iso(NOW - timedelta(hours=hours_ago))
    return dict(id=id_, source=source, company_slug="acme", company_name="Acme", title=title, department="Eng",
                employment_type="FullTime", url=url or f"https://jobs.example.com/{id_}", apply_url=None,
                posted_at=t, updated_at=t, workplace=workplace, location_raw=loc, description_text=desc,
                salary_min=sal, salary_max=(sal * 1.2 if sal else None), salary_currency="USD" if sal else None,
                salary_period=period, eligibility_scope=scope, eligibility_countries=json.dumps(list(countries)),
                eligibility_regions=json.dumps(list(regions)), timezones=None, evidence=evidence,
                needs_review=review, distribution=distribution, source_label=source.title(), canonical_url=None,
                dedupe_key=None, first_seen=t, last_seen=seen or iso(SEEN), is_open=open_)


FIXTURE = [
    job("ashby:acme:1", "Global Engineer", "global", evidence="Work from anywhere in the world"),
    job("ashby:acme:2", "US Only Engineer", "countries", ["US"], evidence="Remote (US)", sal=150000, period="year"),
    job("ashby:acme:3", "Peru Analyst", "countries", ["PE"], evidence="debe residir en Perú", hours_ago=50,
        workplace="hybrid"),
    job("ashby:acme:4", "LATAM Designer", "regions", regions=["LATAM"], evidence="Remote - LATAM", hours_ago=100),
    job("ashby:acme:5", "NA Manager", "regions", regions=["NA"], evidence="North America", hours_ago=200),
    job("ashby:acme:6", "Mystery Role", "unknown", evidence="Remote", review=1),
    job("ashby:acme:7", "Closed Global", "global", open_=0),
    job("ashby:acme:8", "<script>alert(1)</script> Hacker", "countries", ["DE"],
        evidence='<img src=x onerror=alert(2)> "Berlin"', desc="<b>bold</b> " + "word " * 400,
        url="javascript:alert(3)"),
    job("getonbrd:x:9", "Link Only Dev", "countries", ["CL"], source="getonbrd", distribution="link_only",
        desc="", evidence="Santiago, Chile"),
    job("lever:acme:10", "100% Remote QA_lead", "regions", regions=["EMEA"], evidence="EMEA", workplace="onsite",
        source="lever", sal=40, period="hour", hours_ago=30),
    job("ashby:acme:11", "AMER Sales", "regions", regions=["AMER"], evidence="Americas"),
    job("workday:acme:12", "Sr. Director, Americas Partner Sales", "regions", regions=["AMER"],
        evidence="Sr. Director, Americas Partner Sales", review=1, loc=None, hours_ago=400),
    job("greenhouse:acme:13", "Specialist Solutions Architect, Tax", "regions", regions=["AMER"],
        evidence="AMER", review=1, loc="AMER", hours_ago=400),
    job("workday:acme:14", "Sr Manager, LATAM Controller", "unknown", evidence=None, review=1, loc=None, hours_ago=400),
    job("workday:acme:15", "Regional Sales Manager (Remote, Peru)", "countries", ["PE"],
        evidence="Regional Sales Manager (Remote, Peru)", review=1, loc=None, hours_ago=400),
    # not seen on the company page for days: stale, hidden from every public view
    job("ashby:acme:16", "Stale Global", "global", seen="2020-01-01T00:00:00Z"),
    # flagged by the engine's quality pass as likely fraud: hidden
    job("ashby:acme:17", "Hidden Scam Global", "global"),
]

# engine job_quality rows (job 18+ has none: unchecked jobs stay visible)
QUALITY = [
    ("ashby:acme:1", "en", 0, "[]", 0),
    ("ashby:acme:2", "en", 1, '[{"code": "reposted", "times": 4, "window_days": 120}]', 0),
    ("ashby:acme:3", "es", 0, '[{"code": "open_60d", "days": 70}]', 0),
    ("ashby:acme:4", "es", 1, '[{"code": "open_60d", "days": 120}, {"code": "evergreen_pool"}]', 0),
    ("ashby:acme:5", "en", 1, '[{"code": "open_60d", "days": 120}]', 0),
    ("ashby:acme:17", "en", 0, "[]", 1),
]


def build_db(path):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    cols = list(FIXTURE[0])
    for r in FIXTURE:
        con.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                    [r[c] for c in cols])
    con.execute("INSERT INTO companies (ats, slug, status) VALUES ('ashby','acme','found')")
    con.executemany("INSERT INTO job_quality (job_id, lang, ghost, ghost_reasons, hidden) VALUES (?,?,?,?,?)", QUALITY)
    con.commit()
    con.close()


# The paintings (web/static/atlas/, ~100 MB, public domain) are not in git: python tools/atlas_download.py
ATLAS_OK = os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "static", "atlas", "manifest.json"))
ATLAS_WHY = "atlas images not downloaded (python tools/atlas_download.py)"


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.db = os.path.join(cls.tmp, "jobs.db")
        build_db(cls.db)
        cls.con = Q.connect_ro(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def ids(self, **qs):
        f = Q.parse_filters({k: [str(v)] for k, v in qs.items()})
        total, jobs = Q.search(self.con, f, per_page=100, now=NOW)
        self.assertEqual(total, len(jobs))
        return {j["id"].split(":")[-1] for j in jobs}


class TestCountryEligibility(Base):
    def test_no_country_returns_all_open(self):
        self.assertEqual(self.ids(), {"1", "2", "3", "4", "5", "6", "8", "9", "10", "11", "12", "13", "14", "15"})

    def test_peru(self):
        # global + listed PE + LATAM region + a needs_review row that lists PE.
        # AMER never stands for LATAM (11, 12, 13), and an unknown title-only row never matches (14).
        self.assertEqual(self.ids(pais="PE"), {"1", "3", "4", "15"})

    def test_us(self):
        self.assertEqual(self.ids(pais="US"), {"1", "2", "5"})

    def test_amer_never_matches_a_country(self):
        for c in ("PE", "US", "BR", "MX", "CA"):
            self.assertFalse({"11", "12", "13"} & self.ids(pais=c), c)

    def test_germany_via_emea_and_country(self):
        self.assertEqual(self.ids(pais="DE"), {"1", "8", "10"})

    def test_lowercase_country_ok(self):
        self.assertEqual(self.ids(pais="pe"), self.ids(pais="PE"))

    def test_country_not_in_any_region_gets_global_only(self):
        self.assertEqual(self.ids(pais="ZZ"), {"1"})

    def test_unknown_scope_never_matches_a_country(self):
        for c in ("US", "PE", "DE", "CL"):
            self.assertNotIn("6", self.ids(pais=c))

    def test_closed_jobs_excluded(self):
        self.assertNotIn("7", self.ids(pais="US"))

    def test_invalid_country_ignored(self):
        self.assertEqual(self.ids(pais="USA"), self.ids())
        self.assertEqual(self.ids(pais="1'"), self.ids())


class TestOtherFilters(Base):
    def test_workplace(self):
        self.assertEqual(self.ids(modalidad="hibrido"), {"3"})
        self.assertEqual(self.ids(modalidad="presencial"), {"10"})
        self.assertEqual(self.ids(modalidad="bogus"), self.ids())

    def test_freshness(self):
        self.assertEqual(self.ids(fresco="24h"), {"1", "2", "6", "8", "9", "11"})
        self.assertEqual(self.ids(fresco="3d"), {"1", "2", "3", "6", "8", "9", "10", "11"})
        self.assertNotIn("5", self.ids(fresco="7d"))
        self.assertIn("4", self.ids(fresco="7d"))

    def test_source(self):
        self.assertEqual(self.ids(fuente="lever"), {"10"})

    def test_salary_respects_period(self):
        self.assertEqual(self.ids(salario="100000"), {"2"})
        self.assertEqual(self.ids(salario="30", periodo="hour"), {"10"})
        self.assertEqual(self.ids(salario="30", periodo="year"), {"2"})

    def test_keyword_and_like_wildcards_literal(self):
        self.assertEqual(self.ids(q="peru"), {"3", "15"})
        self.assertEqual(self.ids(q="100%"), {"10"})
        self.assertEqual(self.ids(q="QA_lead"), {"10"})
        self.assertEqual(self.ids(q="%"), {"10"})
        self.assertEqual(self.ids(q="_"), {"10"})

    def test_sort_newest_first(self):
        f = Q.parse_filters({})
        _, jobs = Q.search(self.con, f, per_page=100, now=NOW)
        keys = [j["posted_at"] for j in jobs]
        self.assertEqual(keys, sorted(keys, reverse=True))

    def test_pagination_bounds(self):
        f = Q.parse_filters({"pagina": ["999999"]})
        self.assertEqual(f["pagina"], Q.MAX_PAGE)
        f = Q.parse_filters({"pagina": ["-3"]})
        self.assertEqual(f["pagina"], 1)


class TestSqlSafety(Base):
    def test_injection_in_keyword_is_literal(self):
        self.assertEqual(self.ids(q="' OR 1=1 --"), set())
        self.assertEqual(self.ids(q="x'); DROP TABLE jobs; --"), set())
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], len(FIXTURE))

    def test_injection_in_id(self):
        self.assertIsNone(Q.get_job(self.con, "x' OR '1'='1"))
        self.assertIsNotNone(Q.get_job(self.con, "ashby:acme:1"))

    def test_where_uses_placeholders_only(self):
        f = Q.parse_filters({"q": ["evil'"], "pais": ["QZ"], "fuente": ["lever"], "salario": ["5"],
                             "modalidad": ["remoto"], "fresco": ["24h"]})
        where, params = Q.build_where(f, NOW)
        self.assertNotIn("evil", where)
        self.assertNotIn("QZ", where)
        self.assertNotIn("lever", where)
        self.assertEqual(where.count("?"), len(params))

    def test_connection_is_read_only(self):
        with self.assertRaises(sqlite3.Error):
            self.con.execute("DELETE FROM jobs")
        with self.assertRaises(sqlite3.Error):
            self.con.execute("CREATE TABLE t(x)")


class TestEscaping(Base):
    def test_script_title_escaped_in_search(self):
        f = Q.parse_filters({"pais": ["DE"]})
        total, jobs = Q.search(self.con, f, now=NOW)
        out = R.search_page(f, total, jobs, Q.public_stats(self.con), NOW)
        self.assertNotIn("<script>alert(1)</script>", out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", out)
        self.assertNotIn("<img src=x", out)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", out)
        self.assertNotIn("<script>", out.lower())

    def test_detail_escaped_summary_capped_and_bad_url_dropped(self):
        j = Q.get_job(self.con, "ashby:acme:8")
        out = R.detail_page(j, Q.public_stats(self.con), NOW)
        self.assertNotIn("<script>", out)
        self.assertNotIn("<b>bold</b>", out)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", out)
        self.assertLessEqual(len(j["summary"]), Q.SUMMARY_CHARS + 4)
        self.assertNotIn("javascript:", out)
        self.assertNotIn("Ver oferta original", out)

    def test_original_link_attributes(self):
        out = R.detail_page(Q.get_job(self.con, "ashby:acme:1"), Q.public_stats(self.con), NOW)
        self.assertIn('rel="noopener nofollow noreferrer"', out)
        self.assertIn('href="/ir?id=ashby%3Aacme%3A1"', out)  # counted, then 302 to the job page (test_usage)

    def test_link_only_has_no_description(self):
        j = Q.get_job(self.con, "getonbrd:x:9")
        self.assertEqual(j["summary"], "")
        self.assertNotIn("Resumen", R.detail_page(j, Q.public_stats(self.con), NOW))

    def test_query_value_escaped_in_form(self):
        f = Q.parse_filters({"q": ['"><script>x</script>']})
        out = R.search_page(f, 0, [], Q.public_stats(self.con), NOW)
        self.assertNotIn("<script>x", out)
        self.assertIn("&quot;&gt;&lt;script&gt;", out)


class TestPasswords(unittest.TestCase):
    def test_pbkdf2(self):
        h = S.make_hash("correct horse battery", iterations=2000)
        self.assertTrue(S.check_password("correct horse battery", h))
        self.assertFalse(S.check_password("wrong", h))

    def test_unsalted_sha256_rejected(self):
        import hashlib
        h = "sha256:" + hashlib.sha256(b"pw123").hexdigest()
        self.assertFalse(S.check_password("pw123", h))

    def test_malformed(self):
        for bad in ("", "md5:abc", "pbkdf2_sha256:x:y:z", "sha256", "pbkdf2_sha256:1:00:00"):
            self.assertFalse(S.check_password("pw", bad))


class HttpBase(Base):
    auth = S.Auth("", "")
    rate = 1000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.srv = S.make_server(cls.db, "127.0.0.1", 0, cls.auth, cls.rate)
        cls.port = cls.srv.server_address[1]
        cls.th = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.th.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        super().tearDownClass()

    def req(self, path, method="GET", headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data.decode("utf-8", "replace")


class TestHttpPublic(HttpBase):
    def test_pages_and_headers(self):
        for p in ("/", "/?pais=PE&modalidad=remoto", "/fuentes", "/oferta?id=ashby%3Aacme%3A1", "/static/t-atlas.css"):
            r, _ = self.req(p)
            self.assertEqual(r.status, 200, p)
            self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
            self.assertIn("script-src 'self'", r.getheader("Content-Security-Policy"))
            self.assertNotIn("unsafe", r.getheader("Content-Security-Policy"))
            self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(r.getheader("X-Frame-Options"), "DENY")

    def test_no_inline_script_or_style(self):
        _, body = self.req("/")
        self.assertNotIn("<script>", body)
        self.assertEqual(re.findall(r"<script(?![^>]*\ssrc=)", body), [])
        self.assertNotIn("<style", body)
        self.assertNotIn(" style=", body)

    def test_script_title_escaped_over_http(self):
        _, body = self.req("/?" + urlencode({"pais": "DE"}))
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn("<script>alert(1)</script>", body)

    def test_api_jobs(self):
        r, body = self.req("/api/jobs?pais=PE")
        self.assertEqual(r.status, 200)
        self.assertTrue(r.getheader("Content-Type").startswith("application/json"))
        d = json.loads(body)
        self.assertEqual({j["id"].split(":")[-1] for j in d["jobs"]}, {"1", "3", "4", "15"})
        self.assertNotIn("description_text", body)
        self.assertNotIn("summary", d["jobs"][0])

    def test_api_json_escapes_html(self):
        _, body = self.req("/api/jobs?pais=DE")
        self.assertNotIn("<script>", body)
        self.assertIn("\\u003cscript\\u003e", body)

    def test_api_stats_public(self):
        r, body = self.req("/api/stats")
        self.assertEqual(r.status, 200)
        self.assertNotIn("needs_review", body)

    def test_methods_and_body_limits(self):
        r, _ = self.req("/", method="POST", body="x=1", headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(r.status, 405)
        r, _ = self.req("/?" + "a" * 3000)
        self.assertEqual(r.status, 414)
        r, _ = self.req("/?" + "&".join(f"k{i}=1" for i in range(40)))
        self.assertEqual(r.status, 400)

    def test_404s(self):
        self.assertEqual(self.req("/oferta?id=nope")[0].status, 404)
        self.assertEqual(self.req("/static/../server.py")[0].status, 404)
        self.assertEqual(self.req("/etc/passwd")[0].status, 404)

    def test_panel_hidden_without_auth_config(self):
        self.assertEqual(self.req("/panel")[0].status, 404)
        self.assertEqual(self.req("/api/panel")[0].status, 404)


class TestAtlasDefault(HttpBase):
    """Atlas is the design: no ?tema needed, and any old ?tema=... link still renders Atlas."""

    def test_default_is_atlas_and_tema_is_ignored(self):
        for p in ("/", "/?tema=a", "/?tema=d", "/?tema=zz", "/?tema=atlas", "/fuentes?tema=b",
                  "/oferta?id=ashby%3Aacme%3A1&tema=c", "/creditos?tema=d"):
            r, body = self.req(p)
            self.assertEqual(r.status, 200, p)
            self.assertIn("/static/t-atlas.css", body, p)
            for old in ("t-base.css", "t-d.css", "style.css", "t-a.css"):
                self.assertNotIn(old, body, p)
        _, body = self.req("/?pais=PE")
        self.assertNotIn("tema=", body)  # links no longer carry it
        self.assertNotIn("tema%3D", body)
        self.assertNotIn('name="tema"', body)

    def test_old_design_files_are_gone(self):
        for f in ("style.css", "t-base.css", "t-a.css", "t-d.css", "chivo.woff2", "inter.woff2",
                  "instrument-serif.woff2", "alegreya-sans-400.woff2", "archivo.woff2"):
            self.assertEqual(self.req("/static/" + f)[0].status, 404, f)
        self.assertFalse(hasattr(R, "THEMES"))
        lic = open(os.path.join(os.path.dirname(HERE), "static", "LICENSE-fonts-OFL.txt"), encoding="utf-8").read()
        self.assertNotIn("chivo", lic.lower())
        self.assertIn("Libre Caslon Display", lic)

    def test_peru_shows_why(self):
        _, body = self.req("/?pais=PE")
        self.assertIn("incluye Perú", body)
        self.assertIn("Latinoamérica", body)


class TestHttpThemeAtlas(HttpBase):
    """Tema atlas: paintings per country, catalogue results, credits page, image serving."""
    PAGES = ("/?tema=atlas", "/?pais=PE&tema=atlas", "/?pais=DE&modalidad=remoto&tema=atlas", "/fuentes?tema=atlas",
             "/oferta?id=ashby%3Aacme%3A1&tema=atlas", "/oferta?id=ashby%3Aacme%3A8&tema=atlas",
             "/oferta?id=ashby%3Aacme%3A4&pais=PE&tema=atlas", "/creditos", "/creditos?tema=atlas",
             "/oferta?id=nope&tema=atlas", "/no-existe?tema=atlas")

    def test_accepted_standalone_and_csp_unchanged(self):
        for p in self.PAGES:
            r, body = self.req(p)
            self.assertIn(r.status, (200, 404), p)
            self.assertIn("/static/t-atlas.css", body, p)
            self.assertNotIn("t-base.css", body, p)
            want = [f'<script defer src="/static/{R.MODO_JS}">']
            if p.startswith("/?"):  # the search page also gets the in-place filter script
                want.append(f'<script defer src="/static/{R.APP_JS}">')
            self.assertEqual(re.findall(r"<script[^>]*>", body), want, p)
            self.assertNotIn("<style", body, p)
            self.assertNotIn(" style=", body, p)
            self.assertEqual(r.getheader("Content-Security-Policy"), S.CSP, p)
        self.assertIn("img-src 'self'", S.CSP)
        self.assertNotIn("data:", S.CSP)

    @unittest.skipUnless(ATLAS_OK, ATLAS_WHY)
    def test_picture_with_srcset_and_hero_priority(self):
        _, body = self.req("/?tema=atlas")
        self.assertIn('<picture class="sharp">', body)
        self.assertIn('type="image/avif"', body)
        self.assertIn('type="image/webp"', body)
        self.assertIn('media="(max-width: 700px)"', body)  # the tall crop for phones
        self.assertIn("kensett-lake-george.wide.3200.", body)
        self.assertIn(" 3200w", body)
        self.assertIn('fetchpriority="high"', body)
        self.assertIn('alt="Pintura de un lago', body)
        self.assertIn("John Frederick Kensett", body)
        self.assertIn("<cite>Lake George,</cite> 1869.", body)

    @unittest.skipUnless(ATLAS_OK, ATLAS_WHY)
    def test_country_swaps_the_painting(self):
        for pais, key in (("PE", "church-heart-andes"), ("MX", "church-cotopaxi"), ("CU", "homer-nassau"),
                          ("ES", "greco-toledo"), ("DE", "gifford-tivoli"), ("US", "cole-oxbow"),
                          ("JP", "hokusai-shower"), ("AE", "lear-cedars"), ("ZA", "church-twilight")):
            _, body = self.req(f"/?pais={pais}&tema=atlas")
            self.assertIn(f"art-{key}", body, pais)
            self.assertIn(f"{key}.wide.", body, pais)

    @unittest.skipUnless(ATLAS_OK, ATLAS_WHY)
    def test_mapping_units(self):
        import atlas as A
        self.assertEqual(A.art_for_country(""), "kensett-lake-george")
        self.assertEqual(A.art_for_country("pe"), "church-heart-andes")
        self.assertEqual(A.art_for_country("CO"), "church-cotopaxi")
        self.assertEqual(A.art_for_country("FR"), "gifford-tivoli")
        self.assertEqual(A.art_for_country("CA"), "cole-oxbow")
        self.assertEqual(A.art_for_country("IN"), "hokusai-shower")
        self.assertEqual(A.art_for_country("ZZ"), "church-twilight")
        self.assertEqual(A.art_for_job({"eligibility_regions": ["LATAM"]}), "church-cotopaxi")
        self.assertEqual(A.art_for_job({"eligibility_scope": "global"}), "church-twilight")
        self.assertEqual(A.art_for_job({"eligibility_scope": "global"}, "PE"), "church-heart-andes")
        for key in set(A.ART.values()) | {"heade-marshes"}:
            self.assertIn(key, A.PAINTINGS)
            self.assertIn(key, A.MANIFEST, key)

    def test_every_manifest_file_exists_and_is_served(self):
        import atlas as A
        names = []
        for key, m in A.MANIFEST.items():
            if key.startswith("_"):
                names.append(m)
                continue
            names += [m["lqip"], m["lqip_tall"]]
            for kind in ("wide", "tall"):
                for files in m[kind]["files"].values():
                    names += list(files.values())
        for n in names:
            self.assertIn("/static/atlas/" + n, self.srv.RequestHandlerClass.app.files, n)

    @unittest.skipUnless(ATLAS_OK, ATLAS_WHY)
    def test_image_mime_and_cache_headers(self):
        import atlas as A
        m = A.MANIFEST["kensett-lake-george"]["wide"]["files"]
        for fmt, mime in (("avif", "image/avif"), ("webp", "image/webp"), ("jpg", "image/jpeg")):
            r, _ = self.req("/static/atlas/" + m[fmt]["960"])
            self.assertEqual(r.status, 200, fmt)
            self.assertEqual(r.getheader("Content-Type"), mime)
            self.assertEqual(r.getheader("Cache-Control"), "public, max-age=31536000, immutable")
            self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        r, data = self.req("/static/atlas/" + A.FONT_DISPLAY)
        self.assertEqual(r.getheader("Content-Type"), "font/woff2")
        self.assertIn("immutable", r.getheader("Cache-Control"))
        grain = [p for p in self.srv.RequestHandlerClass.app.files if "/grain." in p][0]
        r, _ = self.req(grain)
        self.assertEqual(r.getheader("Content-Type"), "image/png")
        r, _ = self.req("/static/atlas/" + A.MANIFEST["_css"])
        self.assertTrue(r.getheader("Content-Type").startswith("text/css"))
        # HEAD works, unknown or traversal names do not
        r, _ = self.req("/static/atlas/" + m["avif"]["960"], method="HEAD")
        self.assertEqual(r.status, 200)
        self.assertEqual(self.req("/static/atlas/manifest.json")[0].status, 404)
        self.assertEqual(self.req("/static/atlas/../server.py")[0].status, 404)
        self.assertEqual(self.req("/static/atlas/nope.1234567890.avif")[0].status, 404)
        self.assertEqual(self.req("/static/t-atlas.css")[1].count("immutable"), 0)

    def test_no_em_dash_in_our_copy(self):
        em_dash = chr(0x2014)
        for p in self.PAGES:
            _, body = self.req(p)
            self.assertNotIn(em_dash, body, p)
        _, css = self.req("/static/t-atlas.css")
        self.assertNotIn(em_dash, css)
        import atlas as A
        for p in A.PAINTINGS.values():
            for v in p.values():
                self.assertNotIn(em_dash, v)

    def test_escaping_preserved(self):
        _, body = self.req("/?pais=DE&tema=atlas")
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertNotIn("<img src=x", body)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", body)
        _, body = self.req("/oferta?id=ashby%3Aacme%3A8&tema=atlas")
        self.assertNotIn("<script>", body)
        self.assertNotIn("<b>bold</b>", body)
        self.assertNotIn("javascript:", body)
        self.assertNotIn("Ver oferta original", body)
        _, body = self.req("/?" + urlencode({"q": '"><script>x</script>', "tema": "atlas"}))
        self.assertNotIn("<script>x", body)
        self.assertIn("&quot;&gt;&lt;script&gt;", body)
        r, body = self.req("/oferta?id=ashby%3Aacme%3A1&pais=%22%3E%3Cx&tema=atlas")  # bad pais is dropped
        self.assertEqual(r.status, 200)
        self.assertNotIn("<x", body)

    def test_catalogue_numbers_who_line_and_theme_kept(self):
        _, body = self.req("/?pais=PE&tema=atlas")
        self.assertIn("No. 001", body)
        self.assertIn("Postulan desde Latinoamérica", body)
        self.assertIn("incluye Perú", body)
        self.assertIn("Postulan desde cualquier país", body)
        self.assertIn('class="job-q">“Remote - LATAM”', body)
        self.assertNotIn('name="tema"', body)
        link = body.split('class="job-title" href="')[1].split('"')[0]
        self.assertNotIn("tema=", link)
        self.assertIn("pais=PE", link)
        _, body = self.req("/?pais=PE&tema=atlas&pagina=2")
        self.assertNotIn("No. 001", body)  # numbering continues across pages (fixture has one page)

    def test_detail_band_follows_country_and_wall_text(self):
        _, body = self.req("/oferta?id=ashby%3Aacme%3A4&pais=PE&tema=atlas")
        self.assertIn("art-church-heart-andes", body)
        self.assertIn("<blockquote><p>Remote - LATAM</p></blockquote>", body)
        self.assertIn("Quién puede postular", body)
        self.assertIn('rel="noopener nofollow noreferrer"', body)
        _, body = self.req("/oferta?id=ashby%3Aacme%3A4&tema=atlas")
        self.assertIn("art-church-cotopaxi", body)  # LATAM job, no country chosen

    def test_credits_list_every_painting(self):
        import atlas as A
        r, body = self.req("/creditos?tema=atlas")
        self.assertEqual(r.status, 200)
        for key, p in A.PAINTINGS.items():
            self.assertIn(f'id="{key}"', body)
            self.assertIn(R.e(p["artist"]), body)
            self.assertIn(R.e(p["title"]), body)
            self.assertIn(R.e(p["url"]), body)
        self.assertEqual(body.count("Dominio público (CC0)"), len(A.PAINTINGS))
        self.assertIn("SIL Open Font License", body)


class TestModeUnits(unittest.TestCase):
    def test_safe_return_blocks_open_redirects(self):
        ok = ("/", "/?tema=atlas", "/?pais=PE&tema=atlas", "/oferta?id=ashby%3Aacme%3A1&tema=atlas", "/creditos")
        for v in ok:
            self.assertEqual(S.safe_return(v), v)
        bad = ("//evil.com", "/\\evil.com", "\\\\evil.com", "https://evil.com", "http:/evil.com", "evil.com",
               "/%2F%2Fevil.com", "/%2fevil.com", "/%5Cevil.com", "/x\r\nSet-Cookie: a=b", "/x\nLocation: //e",
               "/a\x00b", "/a\x7fb", "javascript:alert(1)", "", None, "/" + "a" * 600, "/ok\\x")
        for v in bad:
            self.assertEqual(S.safe_return(v), "/", repr(v))

    def test_location_is_ascii_and_single_line(self):
        loc = S.location("/oferta?id=a b&x=ñ\"<")
        loc.encode("ascii")
        self.assertNotIn(" ", loc)
        self.assertNotIn('"', loc)
        self.assertNotIn("<", loc)

    def test_read_mode_strict(self):
        self.assertEqual(S.read_mode("modo=oscuro"), "oscuro")
        self.assertEqual(S.read_mode("a=1; modo=claro; b=2"), "claro")
        for bad in (None, "", "modo=auto", "modo=dark", "modo=oscuro2", "modo= oscuro x", "xmodo=oscuro",
                    'modo="><script>', "modo"):
            self.assertEqual(S.read_mode(bad), "", bad)


class TestHttpMode(HttpBase):
    def follow(self, path, headers=None):
        r, _ = self.req(path, headers=headers)
        return r

    def test_sets_cookie_and_redirects_locally(self):
        r = self.follow("/modo?" + urlencode({"m": "oscuro", "volver": "/?pais=PE&tema=atlas"}))
        self.assertEqual(r.status, 303)
        self.assertEqual(r.getheader("Location"), "/?pais=PE&tema=atlas")
        c = r.getheader("Set-Cookie")
        # not HttpOnly: the theme script writes the same cookie (a theme preference only)
        self.assertEqual(c, "modo=oscuro; Path=/; Max-Age=31536000; SameSite=Lax")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        r = self.follow("/modo?m=claro&volver=/creditos")
        self.assertIn("modo=claro;", r.getheader("Set-Cookie"))
        self.assertEqual(r.getheader("Location"), "/creditos")

    def test_auto_and_unknown_clear_the_cookie(self):
        for m in ("auto", "", "dark", "oscuro%0D%0AX:%20y", "CLARO"):
            r = self.follow(f"/modo?m={m}&volver=/")
            self.assertEqual(r.status, 303, m)
            self.assertIn("modo=; Path=/; Max-Age=0;", r.getheader("Set-Cookie"), m)

    def test_open_redirect_and_header_injection_attempts(self):
        for v in ("//evil.com", "/\\evil.com", "https://evil.com", "%2F%2Fevil.com", "/%2F%2Fevil.com",
                  "%2F%5Cevil.com", "/x%0D%0ASet-Cookie:%20pwn=1", "/x%0ALocation:%20https://evil.com",
                  "evil.com", "javascript:alert(1)", "/" + "a" * 600):
            r, _ = self.req("/modo?m=oscuro&volver=" + v)
            self.assertEqual(r.status, 303, v)
            self.assertEqual(r.getheader("Location"), "/", v)
            self.assertEqual(len(r.headers.get_all("Set-Cookie")), 1, v)
            self.assertNotIn("pwn", str(r.headers), v)
        r, _ = self.req("/modo?m=oscuro")  # no volver at all
        self.assertEqual(r.getheader("Location"), "/")

    def test_secure_only_over_https_from_the_local_tunnel(self):
        r = self.follow("/modo?m=oscuro&volver=/")
        self.assertNotIn("Secure", r.getheader("Set-Cookie"))  # plain http on localhost
        r = self.follow("/modo?m=oscuro&volver=/", headers={"X-Forwarded-Proto": "https"})
        self.assertTrue(r.getheader("Set-Cookie").endswith("; Secure"))
        r = self.follow("/modo?m=auto&volver=/", headers={"CF-Visitor": '{"scheme":"https"}'})
        self.assertTrue(r.getheader("Set-Cookie").endswith("; Secure"))
        r = self.follow("/modo?m=oscuro&volver=/", headers={"X-Forwarded-Proto": "http"})
        self.assertNotIn("Secure", r.getheader("Set-Cookie"))

    def test_https_headers_ignored_from_remote_peers(self):
        class Fake:
            client_address = ("203.0.113.5", 1234)
            headers = {"X-Forwarded-Proto": "https", "CF-Visitor": '{"scheme":"https"}'}
        self.assertFalse(S.is_https(Fake()))
        Fake.client_address = ("127.0.0.1", 1)
        self.assertTrue(S.is_https(Fake()))

    def test_data_theme_rendering_and_fallback(self):
        for cookie, attr in (("modo=oscuro", ' data-theme="dark"'), ("modo=claro", ' data-theme="light"')):
            for p in ("/?tema=atlas", "/?pais=PE&tema=atlas", "/creditos", "/oferta?id=ashby%3Aacme%3A1&tema=atlas",
                      "/no-existe?tema=atlas", "/"):
                _, body = self.req(p, headers={"Cookie": cookie})
                self.assertIn(f'<html lang="es"{attr}>', body, (cookie, p))
        for bad in ("modo=auto", "modo=dark", "modo=%22%3E%3Cscript%3E", 'modo="><script>', "modo=", "other=1"):
            _, body = self.req("/?tema=atlas", headers={"Cookie": bad})
            self.assertIn('<html lang="es">', body, bad)
            self.assertNotIn("data-theme", body.split("<head>")[0], bad)
            self.assertNotIn("<script>", body)  # no inline script, whatever the cookie says
        _, body = self.req("/?tema=atlas")
        self.assertIn('<html lang="es">', body)
        self.assertIn('content="light dark"', body)
        _, body = self.req("/?tema=atlas", headers={"Cookie": "modo=oscuro"})
        self.assertIn('<meta name="color-scheme" content="dark">', body)

    def test_toggle_markup(self):
        for cookie in ("", "modo=oscuro", "modo=claro"):
            _, body = self.req("/?pais=PE&tema=atlas", headers={"Cookie": cookie} if cookie else {})
            self.assertEqual(body.count('<span class="toggle">'), 1, cookie)
            # two links in the same spot; the CSS shows the one opposite to the effective mode
            self.assertIn('<a class="tg tg-to-dark" href="/modo?m=oscuro&amp;volver=%2F%3Fpais%3DPE%26tema%3Datlas" '
                          'aria-label="Cambiar a modo oscuro">', body)
            self.assertIn('<a class="tg tg-to-light" href="/modo?m=claro&amp;volver=%2F%3Fpais%3DPE%26tema%3Datlas" '
                          'aria-label="Cambiar a modo claro">', body)
            self.assertEqual(body.count('class="tg-knob"'), 2)
            self.assertIn("tg-sun", body)
            self.assertIn("tg-moon", body)
            auto = 'href="/modo?m=auto&amp;volver=%2F%3Fpais%3DPE%26tema%3Datlas">Usar el modo del sistema</a>'
            self.assertIn(auto, body)  # always there for the script; hidden unless a mode is forced
            self.assertIn('<p class="auto-mode">' if cookie else '<p class="auto-mode" hidden>', body)
        self.assertNotIn('class="modes', body)

    def test_toggle_css_shows_one_link_per_effective_mode(self):
        _, css = self.req("/static/t-atlas.css")
        self.assertIn(".tg-to-light { display: none; }", css)
        self.assertIn(':root[data-theme="dark"] .tg-to-dark { display: none; }', css)
        self.assertIn(':root[data-theme="dark"] .tg-to-light { display: inline-flex; }', css)
        self.assertIn(":root:not([data-theme]) .tg-to-light { display: inline-flex; }", css)

    def test_html_revalidates_and_varies_on_cookie(self):
        r, body = self.req("/?tema=atlas")
        self.assertEqual(r.getheader("Vary"), "Cookie, X-Radar-Partial")  # the search page has a fragment form
        self.assertEqual(self.req("/fuentes")[0].getheader("Vary"), "Cookie")
        self.assertEqual(r.getheader("Cache-Control"), "no-cache")  # a 303 back must never reuse a stale copy
        tag = r.getheader("ETag")
        self.assertTrue(tag and tag.startswith('"'))
        r2, body2 = self.req("/fuentes?tema=atlas")
        tag2 = r2.getheader("ETag")
        r3, body3 = self.req("/fuentes?tema=atlas", headers={"If-None-Match": tag2})
        self.assertEqual(r3.status, 304)
        self.assertEqual(body3, "")
        r4, _ = self.req("/fuentes?tema=atlas", headers={"If-None-Match": tag2, "Cookie": "modo=oscuro"})
        self.assertEqual(r4.status, 200)  # the cookie changes the page, so the old tag no longer matches
        for p in ("/oferta?id=ashby%3Aacme%3A1&tema=atlas", "/creditos", "/"):
            self.assertEqual(self.req(p)[0].getheader("Cache-Control"), "no-cache", p)
        self.assertEqual(self.req("/oferta?id=nope&tema=atlas")[0].getheader("Cache-Control"), "no-store")
        r, _ = self.req("/static/t-atlas.css")
        self.assertIsNone(r.getheader("Vary"))
        self.assertTrue(r.getheader("Cache-Control").startswith("public"))

    @unittest.skipUnless(ATLAS_OK, ATLAS_WHY)
    def test_blurred_derivatives_exist_and_are_served(self):
        import atlas as A
        for key in A.PAINTINGS:
            b = A.MANIFEST[key]["blur"]
            for kind in ("wide", "tall"):
                for fmt, mime in (("avif", "image/avif"), ("webp", "image/webp")):
                    r, _ = self.req("/static/atlas/" + b[kind]["files"][fmt])
                    self.assertEqual(r.status, 200, (key, kind, fmt))
                    self.assertEqual(r.getheader("Content-Type"), mime)
                    self.assertEqual(r.getheader("Cache-Control"), "public, max-age=31536000, immutable")
        _, body = self.req("/?tema=atlas")
        self.assertIn('<picture class="blurred" aria-hidden="true">', body)
        self.assertIn('<picture class="sharp">', body)
        self.assertIn("kensett-lake-george.blur-wide.1200.", body)
        self.assertIn("kensett-lake-george.blur-tall.640.", body)
        self.assertIn('<div class="sheet">', body)
        _, body = self.req("/oferta?id=ashby%3Aacme%3A4&tema=atlas")
        self.assertIn("church-cotopaxi.blur-wide.1200.", body)

    def test_scroll_dissolve_css(self):
        _, css = self.req("/static/t-atlas.css")
        block = css.split("@supports (animation-timeline: scroll())")[1]
        self.assertIn("@media (prefers-reduced-motion: no-preference)", block)
        self.assertIn("animation-timeline: scroll(root)", block)
        self.assertIn("view-timeline: --band block", block)
        # only compositor-friendly properties are animated (visibility only flips at the end)
        import re
        for name, body in re.findall(r"@keyframes ([\w-]+) \{(.*?)\}\s*\}", css, re.S):
            if name == "modo-reveal":  # the theme switch reveal: clip-path on the view-transition snapshot only
                continue
            props = set(re.findall(r"([a-z-]+)\s*:", body))
            self.assertLessEqual(props, {"opacity", "transform", "visibility"}, name)
        self.assertNotIn("filter", " ".join(b for _, b in re.findall(r"@keyframes ([\w-]+) \{(.*?)\}\s*\}", css, re.S)))
        # outside @supports the blurred layer stays hidden (and lazy, so it is not downloaded)
        self.assertIn(".plate picture.blurred { display: none;", css.split("@supports")[0])

    def test_css_forced_modes(self):
        _, css = self.req("/static/t-atlas.css")
        self.assertIn(":root:not([data-theme])", css)
        self.assertIn(':root[data-theme="dark"]', css)
        self.assertIn(':root[data-theme="light"] { color-scheme: light; }', css)
        media = css.split("@media (prefers-color-scheme: dark)")[1].split("}\n}")[0]
        self.assertIn(":root:not([data-theme])", media)


class TestHttpProto(HttpBase):
    """?proto=1: the opt-in WebGL prototypes (the only pages that may also fetch)."""

    def test_csp_only_relaxed_with_proto(self):
        for p in ("/?tema=atlas", "/?pais=PE&tema=atlas", "/", "/?proto=0", "/creditos", "/static/t-atlas.css",
                  "/api/globo?pais=PE"):
            r, body = self.req(p)
            self.assertEqual(r.getheader("Content-Security-Policy"), S.CSP, p)
            # same-origin fetch only (the in-place filter update); never another origin
            self.assertIn("connect-src 'self';", r.getheader("Content-Security-Policy"), p)
            self.assertNotIn("connect-src 'self' ", r.getheader("Content-Security-Policy"), p)
            self.assertNotIn("proto.js", body, p)
        for p in ("/?proto=1", "/?tema=atlas&proto=1", "/?pais=PE&tema=atlas&proto=1", "/fuentes?tema=atlas&proto=1",
                  "/oferta?id=ashby%3Aacme%3A1&tema=atlas&proto=1", "/creditos?proto=1"):
            r, body = self.req(p)
            csp = r.getheader("Content-Security-Policy")
            self.assertIn("script-src 'self'", csp, p)
            self.assertIn("connect-src 'self'", csp, p)
            self.assertNotIn("unsafe", csp)
            self.assertNotIn("data:", csp)
            self.assertIn("img-src 'self'", csp)

    def test_no_inline_script_anywhere(self):
        import re
        for p in ("/?tema=atlas&proto=1", "/?pais=PE&tema=atlas&proto=1", "/?pais=DE&tema=atlas&proto=1"):
            _, body = self.req(p)
            tags = re.findall(r"<script[^>]*>(.*?)</script>", body, re.S)
            self.assertEqual(tags, ["", ""], p)  # the theme switch and the proto module, both external
            self.assertIn('<script type="module" src="/static/proto/proto.js"></script>', body)
            self.assertIsNone(re.search(r"<[a-zA-Z][^<>]*\son[a-z]+\s*=", body), p)  # no inline event handlers in tags
            self.assertNotIn("javascript:", body)

    def test_proto_kept_through_links_and_form(self):
        _, body = self.req("/?pais=PE&tema=atlas&proto=1")
        self.assertIn('<input type="hidden" name="proto" value="1">', body)
        self.assertIn("proto=1", body.split('class="job-title" href="')[1].split('"')[0])
        self.assertIn('href="/fuentes?proto=1"', body)
        self.assertIn("volver=%2F%3Fpais%3DPE%26tema%3Datlas%26proto%3D1", body)
        _, body = self.req("/?pais=PE&tema=atlas")
        self.assertNotIn("proto", body)

    @unittest.skipUnless(ATLAS_OK, ATLAS_WHY)
    def test_globe_section_and_fallback_list(self):
        _, body = self.req("/?pais=PE&tema=atlas&proto=1")
        self.assertIn('<section class="globe-sec" aria-labelledby="globe-h" data-pais="PE" data-lat="-9.20" data-lng="-75.00">', body)
        self.assertIn('<ol class="globe-list"><li><span class="gl-name">Perú</span><span class="gl-n">2</span></li></ol>', body)
        self.assertIn("ofertas aceptan Perú", body)
        self.assertIn('data-gl-src="/static/atlas/church-heart-andes.wide.1600.', body)
        _, body = self.req("/?tema=atlas&proto=1")
        self.assertNotIn("globe-sec", body)  # only on a country page
        _, body = self.req("/?pais=PE&tema=atlas")
        self.assertNotIn("globe-sec", body)
        self.assertNotIn("data-gl-src", body)

    def test_api_globo_validation_and_shape(self):
        for bad in ("", "ZZ", "P1", "PER", "%3Cx%3E", "pe%27"):
            r, body = self.req("/api/globo?pais=" + bad)
            self.assertEqual(r.status, 400, bad)
            self.assertIn("error", json.loads(body))
        r, body = self.req("/api/globo?pais=pe")
        self.assertEqual(r.status, 200)
        self.assertTrue(r.getheader("Content-Type").startswith("application/json"))
        pts = json.loads(body)
        self.assertEqual(pts, [{"cc": "PE", "lat": -9.2, "lng": -75.0, "n": 2}])
        _, body = self.req("/api/globo?pais=DE")
        for pt in json.loads(body):
            self.assertEqual(set(pt), {"cc", "lat", "lng", "n"})
            self.assertRegex(pt["cc"], r"^[A-Z]{2}$")
            for k in ("lat", "lng", "n"):
                self.assertIsInstance(pt[k], (int, float))
        self.assertNotIn("Berlin", body)  # never job text

    def test_scripts_served_and_vendored_with_licence(self):
        import os
        pdir = os.path.join(os.path.dirname(HERE), "static", "proto")
        names = os.listdir(pdir)
        cobe = [n for n in names if n.startswith("cobe-2.0.1-map.") and n.endswith(".js")]
        self.assertEqual(len(cobe), 1)
        lic = open(os.path.join(pdir, "LICENSE-cobe.txt"), encoding="utf-8").read()
        self.assertIn("MIT License", lic)
        self.assertIn("cobe 2.0.1", lic)
        for n in ("proto.js", "globe.js", "dissolve.js", cobe[0]):
            r, js = self.req("/static/proto/" + n)
            self.assertEqual(r.status, 200, n)
            self.assertEqual(r.getheader("Content-Type"), "text/javascript; charset=utf-8")
            for bad in ("eval(", "new Function", "innerHTML", "document.write", "http://", "https://", "data:image"):
                self.assertNotIn(bad, js, (n, bad))
        self.assertEqual(self.req("/static/proto/" + cobe[0])[0].getheader("Cache-Control"),
                         "public, max-age=31536000, immutable")
        self.assertIn("cobe-2.0.1-map.", self.req("/static/proto/globe.js")[1])
        own = sum(len(self.req("/static/proto/" + n)[1].encode()) for n in ("proto.js", "dissolve.js"))
        self.assertLess(own, 10_000)  # the painterly dissolve stays under ~10 KB of our own JS

    def test_fast_filter_matches_search_filter(self):
        import globo as G
        for pais in ("PE", "US", "DE", "CL", "ZZ", "MX", "FR"):
            w, p = G.where_fast(pais)
            n = self.con.execute("SELECT COUNT(*) FROM jobs WHERE " + w, p).fetchone()[0]
            w2, p2 = Q.build_where({"pais": pais})
            m = self.con.execute("SELECT COUNT(*) FROM jobs WHERE " + w2, p2).fetchone()[0]
            self.assertEqual(n, m, pais)


class TestGlobeUnits(unittest.TestCase):
    def test_location_countries(self):
        import globo as G
        cases = {"Remote, Jakarta Raya, Indonesia | Prague, Praha, Czechia": ["ID", "CZ"], "New York, NY": ["US"],
                 "Remote - LATAM": [], "Alameda, CA": ["US"], "Lima, Perú": ["PE"], "Remote (US)": ["US"],
                 "Berlin, Germany; London, UK": ["DE", "GB"], "Atlanta, Georgia": ["US"], "Tbilisi, Georgia": ["GE"],
                 "": [], None: [], "São Paulo, Brasil": ["BR"]}
        for text, want in cases.items():
            self.assertEqual(G.location_countries(text), want, text)

    def test_every_picker_country_has_a_centroid(self):
        import globo as G
        for cc in geo_es_codes():
            self.assertIn(cc, G.CENTROIDS, cc)


def geo_es_codes():
    import geo_es
    return list(geo_es.COUNTRIES)


class TestHttpModoScript(HttpBase):
    """The one small site-wide script: switches the theme without a reload."""

    def test_served_small_immutable_and_clean(self):
        self.assertRegex(R.MODO_JS, r"^modo\.[0-9a-f]{10}\.js$")
        r, js = self.req("/static/" + R.MODO_JS)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Content-Type"), "text/javascript; charset=utf-8")
        self.assertEqual(r.getheader("Cache-Control"), "public, max-age=31536000, immutable")
        self.assertLess(len(js.encode()), 1700)
        self.assertIn('classList.add("modo-vt")', js)  # scopes the circular reveal to the theme switch
        for bad in ("eval(", "new Function", "innerHTML", "fetch(", "XMLHttpRequest", "http://", "https://"):
            self.assertNotIn(bad, js, bad)
        self.assertIn("preventDefault", js)
        self.assertIn("startViewTransition", js)

    def test_csp_self_everywhere_no_inline(self):
        for p in ("/", "/?tema=atlas", "/?pais=PE&tema=atlas", "/creditos", "/?tema=d", "/fuentes?tema=a"):
            r, body = self.req(p)
            csp = r.getheader("Content-Security-Policy")
            self.assertIn("script-src 'self'", csp, p)
            self.assertNotIn("unsafe", csp, p)
            self.assertIsNone(re.search(r"<script(?![^>]*\ssrc=)[^>]*>", body), p)  # every script has a src
            self.assertNotIn("<script>", body, p)

    def test_toggle_links_still_work_without_script(self):
        _, body = self.req("/?pais=PE&tema=atlas")
        self.assertIn('<a class="tg tg-to-dark" href="/modo?m=oscuro&amp;volver=%2F%3Fpais%3DPE%26tema%3Datlas"', body)
        self.assertIn('<a class="tg tg-to-light" href="/modo?m=claro&amp;volver=%2F%3Fpais%3DPE%26tema%3Datlas"', body)
        r, _ = self.req("/modo?m=oscuro&volver=%2F%3Fpais%3DPE%26tema%3Datlas")
        self.assertEqual(r.status, 303)
        self.assertEqual(r.getheader("Location"), "/?pais=PE&tema=atlas")

    def test_css_reveal_and_reduced_motion(self):
        _, css = self.req("/static/t-atlas.css")
        self.assertIn("::view-transition-new(root) { animation: modo-reveal 0.5s", css)
        self.assertIn("clip-path: circle(0 at var(--vt-x, 100%) var(--vt-y, 0))", css)
        reduce = css.split("@media (prefers-reduced-motion: reduce) {\n  * { transition: none")[1]
        self.assertIn("::view-transition-new(root) { animation: none !important; }", reduce)
        self.assertIn(":root.modo-ready .tg-to-light .tg-knob", css)  # knob slides only after first paint


class TestBlendCss(HttpBase):
    def test_no_panel_edge_and_fade_only_with_scroll_animations(self):
        _, css = self.req("/static/t-atlas.css")
        base, supports = css.split("@supports (animation-timeline: scroll())")[0], css.split("@supports (animation-timeline: scroll())")[1]
        sheet_rules = [r for r in css.split("}") if r.strip().startswith(".sheet")]
        for r in sheet_rules:
            self.assertNotIn("border-radius", r)
            self.assertNotIn("box-shadow", r)
        self.assertNotIn(".sheet::before", base)  # no fade (and no panel) without the scroll effect
        self.assertIn("mask-image: linear-gradient(to bottom, transparent 0, #000 var(--fade))", supports)
        self.assertIn(".sheet::after { z-index: -1; background: url(/static/atlas/grain.", supports)  # grain continues
        self.assertIn("@keyframes atlas-rise", css)


class TestTrustAndFreshness(Base):
    """engine freshness (72 h) and job_quality (hidden, lang, ghost) as the web reads them."""

    def test_stale_and_hidden_are_excluded(self):
        every = self.ids()
        self.assertNotIn("16", every)  # not seen for days
        self.assertNotIn("17", every)  # hidden by the quality pass
        self.assertEqual(Q.visible_cutoff(NOW), "2026-11-29T12:00:00Z")
        where, params = Q.build_where({}, NOW, quality=True)
        self.assertIn("last_seen >= ?", where)
        self.assertIn("COALESCE(q.hidden, 0) = 0", where)
        self.assertEqual(params[0], "2026-11-29T12:00:00Z")
        self.assertIsNone(Q.get_job(self.con, "ashby:acme:17"))     # hidden: no page
        self.assertIsNotNone(Q.get_job(self.con, "ashby:acme:16"))  # stale: old links still open

    def test_unchecked_jobs_stay_visible(self):
        self.assertIn("6", self.ids())  # job 6 has no job_quality row

    def test_idioma_validated_and_filters(self):
        self.assertEqual(Q.parse_filters({"idioma": ["es"]})["idioma"], "es")
        for bad in ("", "xx", "ES", "es'", "pl"):
            self.assertNotIn("idioma", Q.parse_filters({"idioma": [bad]}), bad)
        self.assertEqual(self.ids(idioma="es"), {"3", "4"})
        self.assertEqual(self.ids(idioma="en"), {"1", "2", "5"})

    def test_ghost_wording(self):
        j = lambda g, r: {"ghost": g, "ghost_reasons": json.dumps(r)}
        self.assertEqual(R.ghost_note(j(1, [{"code": "reposted", "times": 4}])), ("Posible oferta fantasma", "republicada 4 veces"))
        self.assertEqual(R.ghost_note(j(1, [{"code": "open_60d", "days": 120}])), ("Posible oferta fantasma", "abierta hace 120 días"))
        self.assertEqual(R.ghost_note(j(1, [{"code": "open_60d", "days": 95}, {"code": "evergreen_pool"}])),
                         ("Posible oferta fantasma", "bolsa de talento"))
        self.assertEqual(R.ghost_note(j(1, [{"code": "posted_90d", "days": 100}])), ("Posible oferta fantasma", "publicada hace 100 días"))
        self.assertEqual(R.ghost_note(j(0, [{"code": "open_60d", "days": 70}])), ("Abierta hace más de 60 días", ""))
        self.assertEqual(R.ghost_note(j(0, [])), ("", ""))
        self.assertEqual(R.ghost_note({"ghost": 0, "ghost_reasons": "not json"}), ("", ""))
        self.assertEqual(R.ghost_note({"ghost": 1, "ghost_reasons": '[{"code": "<b>x</b>"}]'}), ("Posible oferta fantasma", ""))

    def test_verified_line(self):
        self.assertEqual(R.verified({"last_seen": iso(NOW - timedelta(minutes=12))}, NOW), "verificada hace 12 min")
        self.assertEqual(R.verified({}, NOW), "")

    def test_works_without_quality_table(self):
        path = os.path.join(self.tmp, "noq.db")
        con = sqlite3.connect(path)
        con.executescript(SCHEMA.split("CREATE TABLE job_quality")[0])
        cols = list(FIXTURE[0])
        for r in FIXTURE:
            con.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", [r[c] for c in cols])
        con.commit()
        con.close()
        ro = Q.connect_ro(path)
        f = Q.parse_filters({"idioma": ["es"]})
        total, jobs = Q.search(ro, f, per_page=100, now=NOW)
        self.assertIn("17", {j["id"].split(":")[-1] for j in jobs})  # nothing to hide it
        self.assertNotIn("16", {j["id"].split(":")[-1] for j in jobs})  # still stale
        s = Q.owner_stats(ro)
        self.assertIsNone(s["quality"])
        self.assertEqual(s["crawl_runs"], [])
        self.assertIn("Sin datos de job_quality", R.panel_page(s))
        ro.close()

    def test_index_matches_sql(self):
        import jobindex as J
        ix = J.JobIndex(self.db)
        ix.build(now=SEEN)
        combos = [{}, {"pais": "PE"}, {"pais": "US"}, {"pais": "DE"}, {"pais": "ZZ"}, {"modalidad": "hibrido"},
                  {"fresco": "24h"}, {"fresco": "3d"}, {"fuente": "lever"}, {"salario": "100000"},
                  {"salario": "30", "periodo": "hour"}, {"idioma": "es"}, {"q": "peru"}, {"q": "100%"}, {"q": "_"},
                  {"pais": "PE", "idioma": "es"}, {"pagina": "2"}]
        for c in combos:
            f = Q.parse_filters({k: [v] for k, v in c.items()})
            for per in (3, 25):
                st, sj = Q.search(self.con, f, per_page=per, now=NOW)
                it, ij = ix.search(self.con, f, per_page=per, now=NOW)
                self.assertEqual((st, [j["id"] for j in sj]), (it, [j["id"] for j in ij]), (c, per))


class TestHttpTrust(HttpBase):
    def test_rows_show_verified_and_ghost_labels(self):
        _, body = self.req("/?pais=US")
        self.assertIn('<p class="job-status"><span>verificada hace', body)
        self.assertIn('<span class="ghost">Posible oferta fantasma: republicada 4 veces</span>', body)
        _, body = self.req("/?pais=PE")
        self.assertIn('<span class="hint">Abierta hace más de 60 días</span>', body)
        self.assertIn('<span class="ghost">Posible oferta fantasma: bolsa de talento</span>', body)
        self.assertNotIn("Hidden Scam", body)
        self.assertNotIn("Stale Global", body)

    def test_detail_shows_verified_and_ghost(self):
        _, body = self.req("/oferta?id=ashby%3Aacme%3A2")
        self.assertIn("<dt>Verificada</dt>", body)
        self.assertIn("verificada hace", body)
        self.assertIn('<p class="detail-status"><span class="ghost">Posible oferta fantasma: republicada 4 veces</span></p>', body)
        self.assertIn("<dt>Idioma</dt><dd>Inglés</dd>", body)
        self.assertEqual(self.req("/oferta?id=ashby%3Aacme%3A17")[0].status, 404)

    def test_idioma_select_in_form(self):
        _, body = self.req("/?idioma=es")
        self.assertIn('<select name="idioma" id="f-idioma"><option value="">Todos</option><option value="es" selected>Español</option>', body)
        self.assertIn('<details class="more" open>', body)
        _, body = self.req("/?idioma=zz")
        self.assertIn('<option value="es">Español</option>', body)

    def test_api_jobs_excludes_hidden_stale_and_has_lang_ghost(self):
        _, body = self.req("/api/jobs?por_pagina=100")
        d = json.loads(body)
        ids = {j["id"].split(":")[-1] for j in d["jobs"]}
        self.assertNotIn("16", ids)
        self.assertNotIn("17", ids)
        two = [j for j in d["jobs"] if j["id"] == "ashby:acme:2"][0]
        self.assertEqual((two["lang"], two["ghost"]), ("en", True))
        six = [j for j in d["jobs"] if j["id"] == "ashby:acme:6"][0]
        self.assertEqual((six["lang"], six["ghost"]), (None, False))
        _, body = self.req("/api/jobs?idioma=es&por_pagina=100")
        self.assertEqual({j["id"].split(":")[-1] for j in json.loads(body)["jobs"]}, {"3", "4"})
        _, body = self.req("/api/stats")
        self.assertEqual(json.loads(body)["open_jobs"], len(self.ids()))


class TestHttpPanelEngine(HttpBase):
    auth = S.Auth("leo", S.make_hash("a-long-test-password", iterations=2000))

    def basic(self):
        return {"Authorization": "Basic " + base64.b64encode(b"leo:a-long-test-password").decode()}

    def test_panel_quality_and_missing_crawl_runs(self):
        r, body = self.req("/panel", headers=self.basic())
        self.assertEqual(r.status, 200)
        self.assertIn("/static/t-atlas.css", body)
        self.assertIn("Sin datos de crawl_runs", body)  # the fixture has no crawl_runs table
        self.assertIn("Posible fantasma", body)
        self.assertIn("<dt>Ocultas (posible fraude)</dt><dd>1</dd>", body)
        r, body = self.req("/api/panel", headers=self.basic())
        s = json.loads(body)
        self.assertEqual(s["quality"]["hidden"], 1)
        self.assertEqual(s["quality"]["ghost"], 3)
        self.assertEqual(s["quality"]["hint"], 1)
        self.assertEqual(s["crawl_runs"], [])

    def test_panel_reads_crawl_runs(self):
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE IF NOT EXISTS crawl_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, "
                    "finished_at TEXT, mode TEXT, boards_due INTEGER, boards_crawled INTEGER, boards_failed INTEGER, "
                    "jobs_seen INTEGER, jobs_new INTEGER, closed_missing INTEGER, closed_verified INTEGER, "
                    "closed_gone INTEGER, closed_stale INTEGER, closed_excluded INTEGER, boards_gone INTEGER, "
                    "feed_jobs INTEGER, requests INTEGER, duration_s REAL, notes TEXT)")
        con.execute("INSERT INTO crawl_runs (started_at, mode, boards_crawled, boards_failed, jobs_new, closed_missing, "
                    "closed_verified, closed_gone, closed_stale, closed_excluded, duration_s) "
                    "VALUES ('2026-12-03T10:00:00Z', 'due', 812, 3, 140, 20, 2, 1, 5, 0, 734.2)")
        con.commit()
        con.close()
        try:
            _, body = self.req("/panel", headers=self.basic())
            self.assertIn("<td>03/12/2026 10:00 UTC</td><td>due</td><td>734 s</td><td>812 / 3</td><td>140</td><td>28</td>", body)
        finally:
            con = sqlite3.connect(self.db)
            con.execute("DROP TABLE crawl_runs")
            con.commit()
            con.close()

    def test_panel_async_never_blocks(self):
        """Production mode: the slow catalogue numbers come from a background thread; the page answers at once."""
        app = self.srv.RequestHandlerClass.app
        app.panel_async, app.panel_cache, app.panel_busy = True, (None, 0.0), False
        try:
            r, body = self.req("/panel", headers=self.basic())
            self.assertEqual(r.status, 200)
            self.assertIn("Estamos calculando", body)
            self.assertIn("Uso (anónimo)", body)              # usage shows while waiting
            for _ in range(100):
                if app.panel_cache[0] is not None:
                    break
                time.sleep(0.05)
            _, body = self.req("/panel", headers=self.basic())
            self.assertIn("Posible fantasma", body)
            self.assertIn("calculadas hace menos de un minuto", body)
            _, body = self.req("/api/panel", headers=self.basic())
            self.assertFalse(json.loads(body)["computing"])
        finally:
            app.panel_async, app.panel_cache = False, (None, 0.0)


class TestAtlasUnits(unittest.TestCase):
    def test_monogram(self):
        self.assertEqual(R.monogram("acme"), "A")
        self.assertEqual(R.monogram("3m"), "3")
        self.assertEqual(R.monogram("  (Ñandú) SA"), "Ñ")
        self.assertEqual(R.monogram(""), "")
        self.assertEqual(R.monogram(None), "")

    def test_live_line(self):
        stats = {"open_jobs": 8185, "companies": 10, "last_crawl": iso(NOW - timedelta(minutes=20))}
        self.assertIn("Revisado hace 20 min", R.atlas_live(stats, NOW))
        stale = dict(stats, last_crawl=iso(NOW - timedelta(days=2)))
        self.assertIn("Última revisión", R.atlas_live(stale, NOW))
        self.assertEqual(R.atlas_live({"open_jobs": 0, "companies": 0, "last_crawl": None}, NOW), "")


class TestHttpAuth(HttpBase):
    auth = S.Auth("leo", S.make_hash("a-long-test-password", iterations=2000))

    def basic(self, user, pw):
        return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}

    def test_public_pages_need_no_password(self):
        self.assertEqual(self.req("/")[0].status, 200)
        self.assertEqual(self.req("/api/jobs")[0].status, 200)

    def test_panel_requires_auth(self):
        r, _ = self.req("/panel")
        self.assertEqual(r.status, 401)
        self.assertIn("Basic", r.getheader("WWW-Authenticate"))
        self.assertEqual(self.req("/panel", headers=self.basic("leo", "wrong"))[0].status, 401)
        self.assertEqual(self.req("/panel", headers=self.basic("eve", "a-long-test-password"))[0].status, 401)
        self.assertEqual(self.req("/panel", headers={"Authorization": "Basic !!!"})[0].status, 401)

    def test_panel_ok_with_password(self):
        r, body = self.req("/panel", headers=self.basic("leo", "a-long-test-password"))
        self.assertEqual(r.status, 200)
        self.assertIn("Ver todo", body)
        self.assertIn("Mystery Role", body)
        self.assertIn("private", r.getheader("Cache-Control"))
        self.assertNotIn("<script>alert(1)", body)
        r, body = self.req("/api/panel", headers=self.basic("leo", "a-long-test-password"))
        self.assertEqual(r.status, 200)
        self.assertIn("needs_review_locations", json.loads(body))


class TestLoginLimiterPeek(unittest.TestCase):
    def test_blocked_peeks_without_counting(self):
        lim = S.RateLimiter(3)
        self.assertFalse(lim.blocked("ip", now=0))
        for _ in range(3):
            lim.allow("ip", now=0)
        self.assertTrue(lim.blocked("ip", now=0))
        self.assertTrue(lim.blocked("ip", now=0))  # peeking does not change the count
        self.assertFalse(lim.blocked("ip", now=61))  # next window
        self.assertFalse(lim.blocked("other", now=0))

    def test_refund_returns_a_reserved_slot(self):
        lim = S.RateLimiter(2)
        self.assertTrue(lim.allow("ip", now=0))
        lim.refund("ip", now=0)
        self.assertTrue(lim.allow("ip", now=0))
        self.assertTrue(lim.allow("ip", now=0))
        self.assertFalse(lim.allow("ip", now=0))


class TestHttpRateLimit(HttpBase):
    rate = 5

    def test_api_rate_limited_per_ip(self):
        codes = [self.req("/api/jobs", headers={"CF-Connecting-IP": "203.0.113.9"})[0].status for _ in range(7)]
        self.assertEqual(codes[:5], [200] * 5)
        self.assertEqual(codes[5:], [429, 429])
        # another client is not affected
        self.assertEqual(self.req("/api/jobs", headers={"CF-Connecting-IP": "203.0.113.10"})[0].status, 200)
        # static and detail pages are not limited
        self.assertEqual(self.req("/static/t-atlas.css", headers={"CF-Connecting-IP": "203.0.113.9"})[0].status, 200)

    def test_limiter_unit(self):
        rl = S.RateLimiter(2)
        self.assertTrue(rl.allow("a", now=0))
        self.assertTrue(rl.allow("a", now=1))
        self.assertFalse(rl.allow("a", now=2))
        self.assertTrue(rl.allow("a", now=61))


class TestHttpLiveFilters(HttpBase):
    """In-place filter updates: the X-Radar-Partial fragment response and the script that uses it."""
    P = {"X-Radar-Partial": "1"}

    def test_partial_headers(self):
        r, body = self.req("/?pais=PE", headers=self.P)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(r.getheader("Content-Security-Policy"), S.CSP)
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.getheader("X-Frame-Options"), "DENY")
        self.assertEqual(r.getheader("Referrer-Policy"), "no-referrer")
        self.assertEqual(r.getheader("Vary"), "Cookie, X-Radar-Partial")
        self.assertEqual(r.getheader("Cache-Control"), "no-cache")
        full_r, _ = self.req("/?pais=PE")
        self.assertEqual(full_r.getheader("Vary"), "Cookie, X-Radar-Partial")
        self.assertNotEqual(r.getheader("ETag"), full_r.getheader("ETag"))  # never confused in a cache

    def test_partial_content_is_only_the_regions(self):
        _, body = self.req("/?pais=PE&modalidad=remoto", headers=self.P)
        self.assertTrue(body.startswith("<!doctype html>"))
        self.assertIn('<meta name="robots" content="noindex">', body)
        self.assertIn("<title>", body)
        self.assertEqual(body.count('<section class="hero'), 1)
        self.assertEqual(body.count('<section class="cat"'), 1)
        self.assertIn("art-church-heart-andes", body)
        self.assertIn("aceptan postulantes desde", body)
        self.assertIn('<input type="hidden" name="modalidad" value="remoto">', body)
        for absent in ("<script", "<link", 'class="bar"', 'class="foot"', "<style", " style=", 'id="anuncio"'):
            self.assertNotIn(absent, body, absent)
        # the same markup as the full page, region for region
        _, full = self.req("/?pais=PE&modalidad=remoto")
        cat = body.split('<section class="cat"')[1].split("</section>")[0]
        self.assertIn(cat, full)

    def test_partial_escaping(self):
        _, body = self.req("/?pais=DE", headers=self.P)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", body)
        _, body = self.req("/?" + urlencode({"q": '"><script>x</script>'}), headers=self.P)
        self.assertNotIn("<script>x", body)
        self.assertIn("&quot;&gt;&lt;script&gt;", body)
        self.assertIsNone(re.search(r"<[a-zA-Z][^<>]*\son[a-z]+\s*=", body))

    def test_partial_only_for_exact_header_and_not_with_proto(self):
        for h in ({"X-Radar-Partial": "0"}, {"X-Radar-Partial": "yes"}, {}):
            _, body = self.req("/?pais=PE", headers=h)
            self.assertIn('class="bar"', body, h)
        _, body = self.req("/?pais=PE&proto=1", headers=self.P)
        self.assertIn('class="bar"', body)
        _, body = self.req("/fuentes", headers=self.P)  # other pages ignore it
        self.assertIn('class="bar"', body)

    def test_full_page_has_live_region_and_script_without_inline_code(self):
        _, body = self.req("/?pais=PE")
        self.assertIn('<p class="sr-only" id="anuncio" role="status" aria-live="polite"></p>', body)
        self.assertIn('<p class="result-head" tabindex="-1">', body)
        self.assertRegex(R.APP_JS, r"^app\.[0-9a-f]{10}\.js$")
        self.assertIn(f'<script defer src="/static/{R.APP_JS}"></script>', body)
        self.assertEqual(re.findall(r"<script(?![^>]*\ssrc=)", body), [])
        self.assertEqual(re.findall(r"<script[^>]*>(.*?)</script>", body, re.S), ["", ""])
        for p in ("/fuentes", "/creditos", "/oferta?id=ashby%3Aacme%3A1", "/?proto=1"):
            self.assertNotIn("/static/app.", self.req(p)[1], p)  # only the search page needs it
        # no-JS path unchanged: a real GET form and real links
        self.assertIn('<form class="finder" method="get" action="/" role="search">', body)
        self.assertIn('class="opt" href="/?pais=PE&amp;modalidad=remoto"', body)

    def test_app_script_served_small_and_clean(self):
        r, js = self.req("/static/" + R.APP_JS)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Content-Type"), "text/javascript; charset=utf-8")
        self.assertEqual(r.getheader("Cache-Control"), "public, max-age=31536000, immutable")
        self.assertLess(len(js.encode()), 6144)
        for bad in ("eval(", "new Function", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
                    "http://", "https://", "localStorage"):
            self.assertNotIn(bad, js, bad)
        for need in ("X-Radar-Partial", "AbortController", "pushState", "popstate", "startViewTransition",
                     "preventScroll: true", "aria-busy", "decode()"):
            self.assertIn(need, js, need)
        import hashlib
        self.assertEqual(R.APP_JS.split(".")[1], hashlib.sha256(js.encode()).hexdigest()[:10])

    def test_css_transitions_and_loading(self):
        _, css = self.req("/static/t-atlas.css")
        self.assertIn("@view-transition { navigation: auto; }", css)
        self.assertIn(".hero .plate, .band .plate { view-transition-name: atlas-art; }", css)
        self.assertIn(".cat[aria-busy=\"true\"] .cat-head::after", css)
        self.assertIn(":root.swapping { overflow-anchor: none; }", css)
        self.assertIn(":root.modo-vt::view-transition-new(root) { animation: modo-reveal", css)




class TestIndexCache(Base):
    def test_round_trip_and_age_and_owner(self):
        import time
        import jobindex as J
        DB_PATH = self.db
        d = self.tmp
        p = os.path.join(d, "c", "idx.pickle")
        idx = J.JobIndex(DB_PATH, cache_path=p, log=lambda m: None)
        s = idx.build()
        idx.save_cache(s)
        self.assertTrue(os.path.isfile(p))
        fresh = J.JobIndex(DB_PATH, cache_path=p, log=lambda m: None)
        self.assertTrue(fresh.load_cache())
        self.assertEqual(fresh.snap.ids, s.ids)
        old = time.time() - J.CACHE_MAX_AGE - 10
        os.utime(p, (old, old))
        self.assertFalse(J.JobIndex(DB_PATH, cache_path=p, log=lambda m: None).load_cache())
        self.assertFalse(J.JobIndex(DB_PATH, cache_path=os.path.join(d, "missing"), log=lambda m: None).load_cache())
        with open(p, "wb") as fh:
            fh.write(b"garbage")
        os.utime(p, None)
        self.assertFalse(J.JobIndex(DB_PATH, cache_path=p, log=lambda m: None).load_cache())


# ---------------------------------------------------------------- /empresas

def co_job(id_, src, slug, name, title, scope, countries=(), regions=(), workplace="remote", hours_ago=1, review=0,
           open_=1, seen=None):
    j = job(id_, title, scope, countries, regions, workplace=workplace, hours_ago=hours_ago, source=src,
            review=review, open_=open_, seen=seen)
    j.update(company_slug=slug, company_name=name)
    return j


# grafana: remote but US only (0 for Peru); supa: mostly global; lat: LATAM + one Peru hybrid;
# wd: a Workday-style slug; evil: a hostile name; old: stale and closed jobs that must never count
CO_FIXTURE = [
    co_job("g1", "greenhouse", "grafanalabs", "Grafana Labs", "Backend Engineer", "countries", ["US"]),
    co_job("g2", "greenhouse", "grafanalabs", "Grafana Labs", "Frontend Engineer", "countries", ["US"], hours_ago=2),
    co_job("g3", "greenhouse", "grafanalabs", "Grafana Labs", "SRE", "regions", regions=["NA"], hours_ago=3),
    co_job("s1", "ashby", "supabase", "Supabase", "Support Engineer", "global", hours_ago=1),
    co_job("s2", "ashby", "supabase", "Supabase", "Product Designer", "global", hours_ago=2),
    co_job("s3", "ashby", "supabase", "Supabase", "Database Engineer", "global", hours_ago=3),
    co_job("s4", "ashby", "supabase", "Supabase", "Growth Designer", "global", hours_ago=4),
    co_job("s5", "ashby", "supabase", "Supabase", "US Sales", "countries", ["US"], hours_ago=5),
    co_job("s6", "ashby", "supabase", "Supabase", "Office Admin", "global", workplace="onsite", hours_ago=6),
    co_job("l1", "lever", "latamco", "LatamCo", "Data Analyst", "regions", regions=["LATAM"], hours_ago=2),
    co_job("l2", "lever", "latamco", "LatamCo", "Designer Sr", "regions", regions=["LATAM"], hours_ago=1),
    co_job("l3", "lever", "latamco", "LatamCo", "Lima Ops", "countries", ["PE"], workplace="hybrid", hours_ago=1),
    co_job("l4", "lever", "latamco", "LatamCo", "Peru maybe", "countries", ["PE"], review=1, hours_ago=8),
    co_job("w1", "workday", "intel.wd1/External", "Intel", "Chip Designer", "global", hours_ago=7),
    co_job("e1", "ashby", "evil", '<script>alert("co")</script> Evil', "<b>x</b> role", "global", hours_ago=9),
    co_job("o1", "ashby", "old", "OldCo", "Stale one", "global", seen="2020-01-01T00:00:00Z"),
    co_job("o2", "ashby", "old", "OldCo", "Closed one", "global", open_=0),
    co_job("a1", "ashby", "amer", "AmerCo", "AMER rep", "regions", regions=["AMER"]),
]


def build_co_db(path):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    cols = list(CO_FIXTURE[0])
    for r in CO_FIXTURE:
        con.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", [r[c] for c in cols])
    con.commit()
    con.close()


class CoBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.db = os.path.join(cls.tmp, "co.db")
        build_co_db(cls.db)
        cls.con = Q.connect_ro(cls.db)
        import jobindex as J
        cls.ix = J.JobIndex(cls.db, log=lambda m: None)
        cls.ix.build(now=SEEN)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def rows(self, **qs):
        f = Q.parse_company_filters({k: [str(v)] for k, v in qs.items()})
        cf = Q.company_query(f)
        sql = Q.companies(self.con, cf)
        ix = self.ix.company_details(cf, [dict(r) for r in self.ix.companies(cf, now=SEEN)], now=SEEN)
        self.assertEqual(sql, ix, qs)  # the index and the SQL path give the very same rows
        return [(r["key"], r["n"], r["total"]) for r in sql], sql


class TestCompanies(CoBase):
    def test_ranking_math_peru_remote(self):
        got, rows = self.rows(pais="PE")
        # supabase: 4 global remote of 5 remote (s6 is onsite); latamco: l1, l2 (LATAM) + l4 (review, lists PE)
        # of 3 remote (l3 is hybrid); grafana (US/NA only) and AMER never count; stale/closed never seen
        self.assertEqual(got, [("ashby:supabase", 4, 5), ("lever:latamco", 3, 3), ("ashby:evil", 1, 1),
                               ("workday:intel.wd1/External", 1, 1)])
        s = rows[0]
        self.assertEqual(s["name"], "Supabase")
        self.assertEqual(s["top"], ["s1", "s2", "s3"])  # newest first
        self.assertEqual(s["workplace"], "remote")
        self.assertEqual(s["seen"], max(j["last_seen"] for j in CO_FIXTURE if j["id"] in ("s1", "s2", "s3", "s4")))
        self.assertNotIn("greenhouse:grafanalabs", [k for k, _, _ in got])

    def test_us_all_modes_and_titles(self):
        got, _ = self.rows(pais="US", modalidad="todas")
        self.assertEqual(got[0], ("ashby:supabase", 6, 6))
        self.assertIn(("greenhouse:grafanalabs", 3, 3), got)
        got, _ = self.rows(pais="PE", modalidad="hibrido")
        self.assertEqual(got, [("lever:latamco", 1, 1)])
        got, _ = self.rows(pais="PE", q="designer")  # title only, any case; the denominator follows it
        # ties: share, then name (Intel before LatamCo)
        self.assertEqual(got, [("ashby:supabase", 2, 2), ("workday:intel.wd1/External", 1, 1), ("lever:latamco", 1, 1)])
        got, _ = self.rows(pais="PE", q="supabase")  # the company name is not the title
        self.assertEqual(got, [])

    def test_without_country_only_global(self):
        got, _ = self.rows()
        self.assertEqual(got, [("ashby:supabase", 4, 5), ("ashby:evil", 1, 1), ("workday:intel.wd1/External", 1, 1)])

    def test_more_combinations_agree(self):
        for qs in ({"pais": "DE"}, {"pais": "MX", "modalidad": "presencial"}, {"pais": "PE", "q": "%"},
                   {"pais": "ZZ"}, {"modalidad": "todas"}, {"q": "engineer"}):
            self.rows(**qs)

    def test_parse_company_filters(self):
        P = lambda **k: Q.parse_company_filters({a: [b] for a, b in k.items()})
        self.assertEqual(P(pais="pe"), {"pais": "PE", "pagina": 1})
        for bad in ("ZZ", "PER", "", "<x", "1'"):
            self.assertNotIn("pais", P(pais=bad), bad)
        self.assertNotIn("modalidad", P(modalidad="remoto"))  # the default stays out of links
        self.assertEqual(P(modalidad="todas")["modalidad"], "todas")
        self.assertNotIn("modalidad", P(modalidad="x"))
        self.assertEqual(P(min="10")["min"], "10")
        for bad in ("1", "2", "-3", "abc", "100"):
            self.assertNotIn("min", P(min=bad), bad)
        self.assertEqual(P(q="  a   b ")["q"], "a b")
        self.assertEqual(len(P(q="x" * 500)["q"]), 80)
        self.assertEqual(P(pagina="99999")["pagina"], Q.CO_MAX_PAGE)

    def test_empresa_filter_index_and_sql_agree(self):
        for emp in ("ashby:supabase", "workday:intel.wd1/External", "greenhouse:grafanalabs", "ashby:nope"):
            for extra in ({}, {"pais": "PE"}, {"pais": "US", "modalidad": "remoto"}):
                f = Q.parse_filters({k: [v] for k, v in dict(extra, empresa=emp).items()})
                self.assertEqual(f["empresa"], emp)
                st, sj = Q.search(self.con, f, per_page=100, now=SEEN)
                it, ij = self.ix.search(self.con, f, per_page=100, now=SEEN)
                self.assertEqual((st, [j["id"] for j in sj]), (it, [j["id"] for j in ij]), (emp, extra))
        f = Q.parse_filters({"empresa": ["ashby:supabase"], "pais": ["PE"]})
        self.assertEqual({j["id"] for j in Q.search(self.con, f, per_page=100, now=SEEN)[1]}, {"s1", "s2", "s3", "s4", "s6"})

    def test_empresa_validation_and_placeholders(self):
        for bad in ("supabase", ":x", "ashby:", "ASHBY:x", "ashby:x y", "ashby:../x", "ashby:a:b", "a" * 30 + ":x",
                    "ashby:" + "x" * 200, "ashby:x'--", "ashby:<x>"):
            self.assertNotIn("empresa", Q.parse_filters({"empresa": [bad]}), bad)
        f = Q.parse_filters({"empresa": ["ashby:evil"]})
        where, params = Q.build_where(f, SEEN)
        self.assertNotIn("evil", where)
        self.assertEqual(where.count("?"), len(params))

    def test_countries_with_jobs(self):
        sql = Q.countries_with_jobs(self.con, now=SEEN)
        self.assertEqual(sql, self.ix.countries_with_jobs(now=SEEN))
        self.assertIn("PE", sql)
        self.assertEqual(len(sql), len(__import__("geo_es").COUNTRIES))  # global jobs open every country

    def test_countries_without_global_jobs(self):
        import jobindex as J
        path = os.path.join(self.tmp, "nog.db")
        con = sqlite3.connect(path)
        con.executescript(SCHEMA)
        cols = list(CO_FIXTURE[0])
        for r in CO_FIXTURE:
            if r["eligibility_scope"] != "global":
                con.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                            [r[c] for c in cols])
        con.commit()
        con.close()
        ro = Q.connect_ro(path)
        ix = J.JobIndex(path, log=lambda m: None)
        ix.build(now=SEEN)
        got = Q.countries_with_jobs(ro, now=SEEN)
        self.assertEqual(got, ix.countries_with_jobs(now=SEEN))
        self.assertIn("PE", got)
        self.assertIn("US", got)
        self.assertNotIn("DE", got)
        ro.close()


class TestHttpCompanies(CoBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.srv = S.make_server(cls.db, "127.0.0.1", 0, S.Auth("", ""), 1000, index="sync")
        cls.port = cls.srv.server_address[1]
        cls.th = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.th.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        super().tearDownClass()

    req = HttpBase.req

    def test_route_rows_and_links(self):
        r, body = self.req("/empresas?pais=PE")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Vary"), "Cookie, X-Radar-Partial")
        self.assertIn('<h1 class="picker"><label for="f-pais">Empresas que te aceptan desde</label>', body)
        self.assertIn('<option value="PE" selected>Perú</option>', body)
        self.assertIn('<form class="finder" method="get" action="/empresas" role="search">', body)
        self.assertIn("art-church-heart-andes", body)
        self.assertIn("<strong>4</strong> empresas tienen ofertas remotas que aceptan postulantes desde Perú", body)
        self.assertIn('<p class="co-count"><strong>4</strong> de 5 ofertas remotas te aceptan</p>', body)
        self.assertIn('<p class="co-count"><strong>1</strong> de 1 oferta remota te acepta</p>', body)
        self.assertIn('href="/?pais=PE&amp;modalidad=remoto&amp;empresa=ashby%3Asupabase"', body)
        self.assertIn('href="/oferta?id=s1&amp;pais=PE">Support Engineer</a>', body)
        self.assertNotIn("Growth Designer", body)  # only the newest three titles
        self.assertIn("verificado hace", body)
        self.assertIn("No. 001", body)
        self.assertNotIn("Grafana", body)
        self.assertNotIn("OldCo", body)
        self.assertIn('href="/empresas?pais=PE&amp;min=3"', body)
        self.assertIn('href="/empresas?pais=PE&amp;modalidad=todas"', body)

    def test_filters_and_validation(self):
        _, body = self.req("/empresas?pais=PE&min=3")
        self.assertIn("<strong>2</strong> empresas", body)
        self.assertIn('<input type="hidden" name="min" value="3">', body)
        _, body = self.req("/empresas?pais=PE&min=10")
        self.assertIn("Ninguna empresa", body)
        _, body = self.req("/empresas?pais=US&modalidad=todas")
        self.assertIn("Grafana Labs", body)
        self.assertIn("<strong>3</strong> de 3 ofertas te aceptan", body)
        for bad in ("/empresas?pais=XX", "/empresas?pais=%3Cx%3E", "/empresas?min=abc&modalidad=zz&pagina=-4"):
            r, body = self.req(bad)
            self.assertEqual(r.status, 200, bad)
            self.assertIn("abiertas a postulantes de cualquier país", body, bad)
            self.assertNotIn("<x>", body)
        _, body = self.req("/empresas?pais=PE&pagina=7")
        self.assertIn("Página 7 de 1", body)
        self.assertIn('rel="prev"', body)

    def test_without_country(self):
        _, body = self.req("/empresas")
        self.assertIn("elige un país", body)
        self.assertIn("Que una empresa sea remota no quiere decir que te acepte desde tu país", body)
        self.assertIn("<strong>3</strong> empresas tienen ofertas remotas abiertas a postulantes de cualquier país", body)
        self.assertIn("están abiertas a cualquier país", body)
        self.assertIn("art-kensett-lake-george", body)
        self.assertIn('<link rel="canonical" href="https://jobs.chaskilabs.com/empresas">', body)

    @unittest.skipUnless(ATLAS_OK, ATLAS_WHY)
    def test_seo_tags(self):
        import atlas as A
        _, body = self.req("/empresas?pais=PE&modalidad=hibrido&min=3&q=x")
        head = body.split("</head>")[0]
        self.assertRegex(head, r"<title>Empresas con trabajo híbrido que contratan desde Perú \(verificado hoy\)</title>")
        _, body = self.req("/empresas?pais=PE")
        head = body.split("</head>")[0]
        self.assertIn("<title>Empresas remotas que contratan desde Perú (verificado hoy)</title>", head)
        self.assertIn('<meta name="description" content="4 empresas tienen ofertas remotas abiertas a postulantes '
                      'desde Perú. Entre ellas Supabase, LatamCo, &lt;script&gt;', head)
        self.assertIn('<link rel="canonical" href="https://jobs.chaskilabs.com/empresas?pais=PE">', head)
        self.assertIn('<meta property="og:title" content="Empresas remotas que contratan desde Perú (verificado hoy)">', head)
        og = A.MANIFEST["church-heart-andes"]["og"]
        self.assertRegex(og["file"], r"^church-heart-andes\.og\.1200\.[0-9a-f]{10}\.jpg$")
        self.assertIn(f'<meta property="og:image" content="https://jobs.chaskilabs.com/static/atlas/{og["file"]}">', head)
        self.assertIn('<meta property="og:image:width" content="1200">', head)
        self.assertIn('<meta property="og:image:height" content="630">', head)
        self.assertIn('<meta property="og:url" content="https://jobs.chaskilabs.com/empresas?pais=PE">', head)
        self.assertIn('<meta name="twitter:card" content="summary_large_image">', head)
        r, _ = self.req("/static/atlas/" + og["file"])
        self.assertEqual((r.status, r.getheader("Content-Type"), r.getheader("Cache-Control")),
                         (200, "image/jpeg", "public, max-age=31536000, immutable"))
        for key in A.PAINTINGS:  # every painting has its card
            self.assertIn("/static/atlas/" + A.MANIFEST[key]["og"]["file"], self.srv.RequestHandlerClass.app.files)
        # canonical drops the filters but keeps the page
        _, body = self.req("/empresas?pais=PE&min=3&pagina=2")
        self.assertIn('<link rel="canonical" href="https://jobs.chaskilabs.com/empresas?pais=PE&amp;pagina=2">', body)

    def test_json_ld_item_list(self):
        _, body = self.req("/empresas?pais=PE")
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', body, re.S)
        self.assertEqual(len(blocks), 1)
        self.assertNotIn("<", blocks[0])  # a company name can never close the element
        d = json.loads(blocks[0])
        self.assertEqual((d["@type"], d["numberOfItems"]), ("ItemList", 4))
        self.assertEqual([i["position"] for i in d["itemListElement"]], [1, 2, 3, 4])
        self.assertEqual(d["itemListElement"][0]["name"], "Supabase")
        self.assertEqual(d["itemListElement"][0]["url"],
                         "https://jobs.chaskilabs.com/?pais=PE&modalidad=remoto&empresa=ashby%3Asupabase")
        self.assertIn('<script>alert("co")</script> Evil', [i["name"] for i in d["itemListElement"]])

    def test_csp_unchanged_and_scripts(self):
        r, body = self.req("/empresas?pais=PE")
        self.assertEqual(r.getheader("Content-Security-Policy"), S.CSP)
        self.assertNotIn("unsafe", S.CSP)
        tags = re.findall(r"<script[^>]*>", body)
        self.assertEqual(tags, ['<script type="application/ld+json">', f'<script defer src="/static/{R.MODO_JS}">',
                                f'<script defer src="/static/{R.APP_JS}">'])
        # the only script without src is the JSON-LD data block (never executed, so script-src does not apply)
        self.assertEqual(re.findall(r"<script(?![^>]*\ssrc=)[^>]*>", body), ['<script type="application/ld+json">'])
        self.assertNotIn("<style", body)
        self.assertNotIn(" style=", body)
        self.assertIsNone(re.search(r"<[a-zA-Z][^<>]*\son[a-z]+\s*=", body))

    def test_escaping(self):
        _, body = self.req("/empresas?pais=PE")
        self.assertNotIn('<script>alert("co")</script>', body.split("</head>")[1])
        self.assertIn("&lt;script&gt;alert(&quot;co&quot;)&lt;/script&gt; Evil", body)
        self.assertIn("&lt;b&gt;x&lt;/b&gt; role", body)
        _, body = self.req("/empresas?" + urlencode({"pais": "PE", "q": '"><script>x</script>'}))
        self.assertNotIn("<script>x", body)
        self.assertIn("&quot;&gt;&lt;script&gt;", body)

    def test_partial(self):
        r, body = self.req("/empresas?pais=PE", headers={"X-Radar-Partial": "1"})
        self.assertEqual(r.getheader("Cache-Control"), "no-cache")
        self.assertIn('<meta name="robots" content="noindex">', body)
        self.assertEqual(body.count('<section class="cat"'), 1)
        for absent in ("<script", "<link", 'class="bar"', 'id="anuncio"'):
            self.assertNotIn(absent, body, absent)
        _, full = self.req("/empresas?pais=PE")
        self.assertIn(body.split('<section class="cat"')[1].split("</section>")[0], full)

    def test_search_page_empresa_filter(self):
        _, body = self.req("/?" + urlencode({"pais": "PE", "empresa": "ashby:supabase"}))
        self.assertIn("<strong>5</strong> ofertas en Supabase aceptan postulantes desde Perú", body)  # any modality
        self.assertIn('<input type="hidden" name="empresa" value="ashby:supabase">', body)
        self.assertIn("Ver ofertas de todas las empresas", body)
        _, body = self.req("/?pais=PE")
        self.assertIn('href="/empresas?pais=PE">Qué empresas te aceptan desde Perú</a>', body)
        _, body = self.req("/?empresa=nope")
        self.assertNotIn('name="empresa"', body)
        _, body = self.req("/api/jobs?empresa=workday%3Aintel.wd1%2FExternal")
        self.assertEqual([j["id"] for j in json.loads(body)["jobs"]], ["w1"])

    def test_nav_and_home_link(self):
        _, body = self.req("/")
        self.assertIn('<a href="/empresas">Empresas</a>', body)
        self.assertIn('href="/empresas">Ver qué empresas te aceptan</a>', body)
        _, body = self.req("/empresas")
        self.assertIn('<a href="/empresas" aria-current="page">Empresas</a>', body)

    def test_sitemap_and_robots(self):
        import geo_es
        r, body = self.req("/sitemap.xml")
        self.assertEqual(r.status, 200)
        self.assertTrue(r.getheader("Content-Type").startswith("application/xml"))
        self.assertTrue(body.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        self.assertIn('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">', body)
        locs = re.findall(r"<loc>(.*?)</loc>", body)
        self.assertEqual(locs[:2], ["https://jobs.chaskilabs.com/", "https://jobs.chaskilabs.com/empresas"])
        self.assertIn("https://jobs.chaskilabs.com/empresas?pais=PE", locs)
        self.assertEqual(len(locs), 2 + len(geo_es.COUNTRIES))
        import xml.dom.minidom
        xml.dom.minidom.parseString(body)  # well-formed
        r, body = self.req("/robots.txt")
        self.assertEqual(r.status, 200)
        self.assertTrue(r.getheader("Content-Type").startswith("text/plain"))
        lines = body.splitlines()
        for want in ("User-agent: *", "Allow: /", "Disallow: /api/", "Disallow: /panel", "Disallow: /modo",
                     "Sitemap: https://jobs.chaskilabs.com/sitemap.xml"):
            self.assertIn(want, lines)
        self.assertNotIn("Disallow: /empresas", body)
        self.assertNotIn("Disallow: /\n", body + "\n")

    def test_no_em_dash_and_modes(self):
        for p in ("/empresas", "/empresas?pais=PE", "/empresas?pais=US&modalidad=todas", "/sitemap.xml", "/robots.txt"):
            _, body = self.req(p)
            self.assertNotIn(chr(0x2014), body, p)
        _, body = self.req("/empresas?pais=PE", headers={"Cookie": "modo=oscuro"})
        self.assertIn('<html lang="es" data-theme="dark">', body)

    def test_rate_limited_like_search(self):
        app = self.srv.RequestHandlerClass.app
        old = app.rate
        app.rate = S.RateLimiter(2)
        try:
            ip = {"CF-Connecting-IP": "203.0.113.77"}
            codes = [self.req("/empresas?pais=PE", headers=ip)[0].status for _ in range(3)]
            self.assertEqual(codes, [200, 200, 429])
            self.assertEqual(self.req("/sitemap.xml", headers=ip)[0].status, 200)  # cheap and cached: not limited
        finally:
            app.rate = old


if __name__ == "__main__":
    unittest.main()
