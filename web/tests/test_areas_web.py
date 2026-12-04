"""Area / specialty / level in the web: filter parsing, the SQL path and the in-memory index agree, the search UI
(Más filtros "Área" + "Incluir áreas relacionadas", quick links "Nivel del puesto"), the in-place partial, and
/para-ti (profile keys "a" / "v", ranking by area relation and level distance).

Run from radar/:  python -m pytest -q web/tests/test_areas_web.py
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from urllib.parse import urlencode

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import areas as AREAS  # noqa: E402
import jobindex as J  # noqa: E402
import match as M  # noqa: E402
import queries as Q  # noqa: E402
import render as R  # noqa: E402
from test_web import NOW, HttpBase, build_db  # noqa: E402
import test_match as TM  # noqa: E402

AREA_SCHEMA = """CREATE TABLE job_area (job_id TEXT PRIMARY KEY, area TEXT, spec TEXT, level TEXT, src TEXT,
 checked_at TEXT, fp TEXT);"""
# fixture job number -> (area, spec, level)
AREA_ROWS = {
    "1": ("tecnologia", "tecnologia.software", "analista"),
    "2": ("tecnologia", "tecnologia.software", "senior"),
    "3": ("finanzas", "finanzas.planeamiento", "analista"),
    "4": ("diseno", "diseno.ux", "analista"),
    "5": ("operaciones", None, "jefatura"),
    "6": (None, None, None),
    "8": ("operaciones", "operaciones.logistica", "jefatura"),
    "9": ("operaciones", "operaciones.compras", "analista"),
    "10": ("tecnologia", "tecnologia.qa", "jefatura"),
    "11": ("comercial", "comercial.ventas", "analista"),
}


def add_areas(path):
    con = sqlite3.connect(path)
    con.executescript(AREA_SCHEMA)
    ids = [r[0] for r in con.execute("SELECT id FROM jobs")]
    for jid in ids:
        n = jid.split(":")[-1]
        if n in AREA_ROWS:
            con.execute("INSERT INTO job_area (job_id, area, spec, level) VALUES (?,?,?,?)", (jid,) + AREA_ROWS[n])
    con.commit()
    con.close()


class AreaBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.db = os.path.join(cls.tmp, "jobs.db")
        build_db(cls.db)
        add_areas(cls.db)
        cls.con = Q.connect_ro(cls.db)
        cls.ix = J.JobIndex(cls.db, log=lambda m: None)
        cls.ix.build()

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def both(self, **qs):
        f = Q.parse_filters({k: [str(v)] for k, v in qs.items()})
        total, jobs = Q.search(self.con, f, per_page=100, now=NOW)
        sql = {j["id"].split(":")[-1] for j in jobs}
        t2, jobs2 = self.ix.search(self.con, f, per_page=100, now=NOW)
        idx = {j["id"].split(":")[-1] for j in jobs2}
        self.assertEqual(sql, idx, qs)
        self.assertEqual(total, t2)
        return sql


class TestParse(unittest.TestCase):
    def p(self, **qs):
        return Q.parse_filters({k: [v] for k, v in qs.items()})

    def test_valid_and_invalid(self):
        self.assertEqual(self.p(area="operaciones")["area"], "operaciones")
        self.assertEqual(self.p(area="operaciones.logistica", rel="1")["rel"], "1")
        self.assertNotIn("area", self.p(area="operaciones.nada"))
        self.assertNotIn("area", self.p(area="'; DROP TABLE jobs; --"))
        self.assertNotIn("rel", self.p(rel="1"))           # rel only with an area
        self.assertNotIn("rel", self.p(area="finanzas", rel="yes"))
        self.assertEqual(self.p(nivel="jefatura")["nivel"], "jefatura")
        self.assertNotIn("nivel", self.p(nivel="boss"))

    def test_expand_related(self):
        a, s, g = AREAS.expand("operaciones.logistica")
        self.assertEqual((a, s, g), (set(), {"operaciones.logistica"}, set()))
        a, s, g = AREAS.expand("operaciones.logistica", related=True)
        self.assertIn("operaciones.compras", s)
        self.assertIn("oficios.conduccion", s)
        self.assertEqual(g, {"operaciones"})
        a, s, g = AREAS.expand("comercial.preventa", related=True)
        self.assertIn("tecnologia", a)   # a related bare area selects all of it

    def test_relation(self):
        self.assertEqual(AREAS.relation("operaciones", "operaciones.logistica", "operaciones.logistica"), "spec")
        self.assertEqual(AREAS.relation("operaciones", "operaciones.compras", "operaciones.logistica"), "area")
        self.assertEqual(AREAS.relation("oficios", "oficios.conduccion", "operaciones.logistica"), "near")
        self.assertIsNone(AREAS.relation("salud", "salud.enfermeria", "operaciones.logistica"))
        self.assertIsNone(AREAS.relation(None, None, "operaciones"))


class TestFilters(AreaBase):
    def test_area_spec_level_agree(self):
        self.assertEqual(self.both(area="tecnologia"), {"1", "2", "10"})
        self.assertEqual(self.both(area="tecnologia.software"), {"1", "2"})
        self.assertEqual(self.both(area="operaciones.logistica"), {"8"})
        self.assertEqual(self.both(area="operaciones.logistica", rel="1"), {"5", "8", "9"})
        self.assertEqual(self.both(area="operaciones"), {"5", "8", "9"})
        self.assertEqual(self.both(nivel="jefatura"), {"5", "8", "10"})
        self.assertEqual(self.both(area="tecnologia", nivel="jefatura"), {"10"})
        self.assertEqual(self.both(area="salud"), set())

    def test_combines_with_other_filters(self):
        self.assertEqual(self.both(area="tecnologia", pais="US"), {"1", "2", "10"} & self.both(pais="US"))
        self.assertEqual(self.both(nivel="analista", q="peru"), {"3"})

    def test_without_table_matches_nothing(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "j.db")
            build_db(p)
            con = Q.connect_ro(p)
            f = Q.parse_filters({"area": ["tecnologia"]})
            self.assertEqual(Q.search(con, f, now=NOW)[0], 0)
            ix = J.JobIndex(p, log=lambda m: None)
            s = ix.build()
            self.assertIsNone(s.area)
            self.assertEqual(ix.search(con, f, now=NOW)[0], 0)
            self.assertGreater(ix.search(con, Q.parse_filters({}), now=NOW)[0], 0)
            con.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_cache_drops_snapshot_of_other_taxonomy(self):
        p = os.path.join(self.tmp, "c", "idx.pickle")
        ix = J.JobIndex(self.db, cache_path=p, log=lambda m: None)
        ix.save_cache(ix.build())
        self.assertTrue(J.JobIndex(self.db, cache_path=p, log=lambda m: None).load_cache())
        old = AREAS.VERSION
        try:
            AREAS.VERSION = "other"
            self.assertFalse(J.JobIndex(self.db, cache_path=p, log=lambda m: None).load_cache())
        finally:
            AREAS.VERSION = old


class TestHttp(HttpBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_areas(cls.db)

    def test_search_page_has_the_filters(self):
        r, html = self.req("/?" + urlencode({"area": "operaciones.logistica", "rel": "1", "nivel": "jefatura"}))
        self.assertEqual(r.status, 200)
        self.assertIn("Nivel del puesto", html)
        self.assertIn('<option value="operaciones.logistica" selected>', html)
        self.assertIn('<optgroup label="Operaciones">', html)
        self.assertIn('name="rel" value="1" checked', html)
        self.assertIn('<input type="hidden" name="nivel" value="jefatura">', html)
        self.assertIn('<details class="more" open>', html)
        self.assertIn('aria-current="true">Jefatura</a>', html)
        self.assertNotIn("—", html)

    def test_partial_and_links_keep_filters(self):
        r, html = self.req("/?area=tecnologia&nivel=senior", headers={"X-Radar-Partial": "1"})
        self.assertEqual(r.status, 200)
        self.assertIn('class="cat"', html)
        self.assertIn("area=tecnologia", html)       # quick links keep the area
        self.assertIn("nivel=senior", html)

    def test_bad_values_are_dropped(self):
        r, html = self.req("/?area=%3Cscript%3E&nivel=x")
        self.assertEqual(r.status, 200)
        self.assertNotIn("<script>", html.split("</head>")[1].replace('<script src', ''))


class TestParaTi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.db = os.path.join(cls.tmp, "m.db")
        TM.build_match_db(cls.db)
        con = sqlite3.connect(cls.db)
        con.executescript(AREA_SCHEMA)
        # alpha:1 software senior, beta:2 software analista, gamma:3 infra senior, delta:4 data analista
        for jid, a, s, lv in (("ashby:alpha:1", "tecnologia", "tecnologia.software", "senior"),
                              ("ashby:beta:2", "tecnologia", "tecnologia.qa", "practicas"),
                              ("ashby:gamma:3", "tecnologia", "tecnologia.infra", "senior"),
                              ("ashby:delta:4", "tecnologia", "tecnologia.datos", "analista"),
                              ("ashby:iota:9", "salud", "salud.enfermeria", "analista")):
            con.execute("INSERT INTO job_area (job_id, area, spec, level) VALUES (?,?,?,?)", (jid, a, s, lv))
        con.commit()
        con.close()
        cls.ix = J.JobIndex(cls.db, log=lambda m: None, taxo=TM.TAXO)
        cls.ix.build(now=TM.SEEN)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def rank(self, **kw):
        prof = M.parse_profile(TM.body(**kw), TM.TAXO)
        s = self.ix.snap
        return {r["id"]: r for r in M.rank(s, s.match, prof, J.JobIndex._ok_combos(s, prof.pais), now=TM.SEEN)[1]}

    def test_validation(self):
        M.parse_profile(TM.body(a=["tecnologia.software", "operaciones"], v="jefatura"), TM.TAXO)
        for bad in ({"a": ["nope"]}, {"a": "tecnologia"}, {"a": ["tecnologia"] * 2}, {"a": ["operaciones"] * 7},
                    {"v": "boss"}, {"v": 3}):
            with self.assertRaises(ValueError, msg=bad):
                M.parse_profile(TM.body(**bad), TM.TAXO)

    def test_area_and_level_move_scores(self):
        base = self.rank()
        same = self.rank(a=["tecnologia.software"])
        other = self.rank(a=["salud.enfermeria"])
        j = "ashby:alpha:1"
        self.assertAlmostEqual(same[j]["score"] - base[j]["score"], M.WEIGHTS["area_spec"], places=5)
        self.assertEqual(same[j]["area_rel"], "spec")
        self.assertEqual(same["ashby:beta:2"]["area_rel"], "area")
        self.assertLess(other[j]["score"], base[j]["score"])
        lv = self.rank(v="jefatura", n="")
        self.assertLess(lv["ashby:beta:2"]["score"], self.rank(n="")["ashby:beta:2"]["score"])

    def test_why_line(self):
        r = self.rank(a=["tecnologia.software"])["ashby:alpha:1"]
        html = R.match_why(r, TM.TAXO)
        self.assertIn("Área: Tecnología: Desarrollo de software, la misma de tu perfil.", html)


if __name__ == "__main__":
    unittest.main()
