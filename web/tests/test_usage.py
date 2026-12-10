"""Anonymous usage counts (usage.py) and the /ir click redirect."""
import os
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import usage as U  # noqa: E402
from test_web import HttpBase  # noqa: E402

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1"
T0 = 1_796_000_000  # a fixed day


class TestUsage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "usage.db")

    def test_counts_reach_disk_without_ip_or_agent(self):
        u = U.Usage(self.path)
        u.hit("vista", "/", now=T0)
        u.hit("busqueda", "  Analista   de DATOS ", now=T0)
        u.visitor("203.0.113.9", UA, now=T0)
        u.visitor("203.0.113.9", UA, now=T0 + 60)     # same visitor, same day: once
        u.visitor("203.0.113.10", UA, now=T0)
        u.flush(now=T0)
        rows = sqlite3.connect(self.path).execute("SELECT day, kind, key, n FROM usage ORDER BY kind").fetchall()
        dump = repr(rows)
        self.assertNotIn("203.0.113", dump)
        self.assertNotIn("iPhone", dump)
        got = {(k, key): n for _, k, key, n in rows}
        self.assertEqual(got[("visitantes", "")], 2)
        self.assertEqual(got[("busqueda", "analista de datos")], 1)

    def test_new_day_forgets_visitors(self):
        u = U.Usage(None)
        u.visitor("1.2.3.4", UA, now=T0)
        u.visitor("1.2.3.4", UA, now=T0 + 86400)
        r = u.report(now=T0 + 86400)
        self.assertEqual([d["visitantes"] for d in r["days"]], [1, 1])

    def test_flush_adds_up_and_report(self):
        u = U.Usage(self.path)
        for _ in range(3):
            u.hit("clic_oferta", now=T0)
            u.flush(now=T0)
        u.hit("clic_portal", "Bumeran", now=T0)
        r = U.Usage(self.path).report(now=T0)
        self.assertEqual(r["days"][0]["clic_oferta"], 3)
        self.assertEqual(r["days"][0]["clic_portal"], 0)  # not flushed by the first instance yet
        self.assertEqual(u.report(now=T0)["days"][0]["clic_portal"], 1)

    def test_old_search_terms_are_dropped(self):
        u = U.Usage(self.path)
        u.hit("busqueda", "viejo", now=T0)
        u.hit("vista", "/", now=T0)
        u.flush(now=T0)
        u.flush(now=T0 + (U.KEEP_TEXT_DAYS + 1) * 86400)
        u.hit("vista", "/", now=T0 + (U.KEEP_TEXT_DAYS + 1) * 86400)
        u.flush(now=T0 + (U.KEEP_TEXT_DAYS + 1) * 86400)
        kinds = {k for (k,) in sqlite3.connect(self.path).execute("SELECT kind FROM usage")}
        self.assertNotIn("busqueda", kinds)
        self.assertIn("vista", kinds)

    def test_key_cap_and_length(self):
        u = U.Usage(None)
        for i in range(U.MAX_KEYS_PER_KIND + 5):
            u.hit("busqueda", f"q{i}", now=T0)
        u.hit("busqueda", "x" * 500, now=T0)
        keys = {k for (_, kind, k) in u.pending if kind == "busqueda"}
        self.assertIn("(otros)", keys)
        self.assertTrue(all(len(k) <= U.MAX_KEY for k in keys))

    def test_bots(self):
        for ua in ("", "Googlebot/2.1", "curl/8.0", "UptimeRobot/2.0", "python-requests/2.31", "HeadlessChrome"):
            self.assertTrue(U.is_bot(ua), ua)
        self.assertFalse(U.is_bot(UA))


class TestHttpUsage(HttpBase):
    H = {"User-Agent": UA}

    def usage(self):
        return self.srv.RequestHandlerClass.app.usage.report()

    def test_pages_searches_and_origin(self):
        before = self.usage()["days"][0] if self.usage()["days"] else {"vistas": 0, "busquedas": 0}
        self.req("/?q=Analista", headers={**self.H, "Referer": "https://www.linkedin.com/feed/"})
        self.req("/fuentes?utm_source=video", headers=self.H)
        self.req("/", headers={"User-Agent": "Googlebot/2.1"})      # not counted
        self.req("/", method="HEAD", headers=self.H)                # not counted
        r = self.usage()
        self.assertEqual(r["days"][0]["vistas"] - before["vistas"], 2)
        self.assertEqual(r["days"][0]["busquedas"] - before["busquedas"], 1)
        origins = dict(r["origenes"])
        self.assertGreaterEqual(origins.get("linkedin.com", 0), 1)
        self.assertGreaterEqual(origins.get("video", 0), 1)

    def test_ir_job_redirects_to_its_own_url(self):
        r, _ = self.req("/ir?id=ashby%3Aacme%3A1", headers=self.H)
        self.assertEqual(r.status, 302)
        self.assertEqual(r.getheader("Location"), "https://jobs.example.com/ashby:acme:1")
        self.assertEqual(r.getheader("Referrer-Policy"), "no-referrer")

    def test_ir_never_redirects_elsewhere(self):
        for p in ("/ir", "/ir?id=nope", "/ir?url=https://evil.example", "/ir?portal=Evil&q=x",
                  "/ir?id=ashby%3Aacme%3A8"):  # javascript: URL in the DB: refused
            r, _ = self.req(p, headers=self.H)
            self.assertEqual(r.status, 404, p)
            self.assertIsNone(r.getheader("Location"), p)

    def test_ir_portal_rebuilds_the_search(self):
        r, _ = self.req("/ir?portal=Computrabajo&q=jefe+de+almacen&pais=PE", headers=self.H)
        self.assertEqual(r.status, 302)
        self.assertEqual(r.getheader("Location"), "https://pe.computrabajo.com/trabajo-de-jefe-de-almacen")
        self.assertGreaterEqual(self.usage()["days"][0]["clic_portal"], 1)

    def test_postular_fake_door_counts_and_links_back(self):
        _, body = self.req("/oferta?id=ashby%3Aacme%3A1", headers=self.H)
        self.assertIn('href="/postular?id=ashby%3Aacme%3A1"', body)
        r, body = self.req("/postular?id=ashby%3Aacme%3A1", headers=self.H)
        self.assertEqual(r.status, 200)
        self.assertIsNone(r.getheader("Location"))
        self.assertIn('href="/oferta?id=ashby%3Aacme%3A1"', body)
        r, body = self.req("/postular?id=https%3A%2F%2Fevil.example", headers=self.H)
        self.assertEqual(r.status, 200)
        self.assertNotIn('href="https://evil', body)
        self.assertNotIn("/oferta?id=https", body)  # unknown id: the back link goes to the search
        self.assertGreaterEqual(self.usage()["days"][0]["postular"], 2)

    def test_detail_and_portals_link_through_ir(self):
        _, body = self.req("/oferta?id=ashby%3Aacme%3A1", headers=self.H)
        self.assertIn('href="/ir?id=ashby%3Aacme%3A1"', body)
        _, body = self.req("/?q=jefe&pais=PE", headers=self.H)
        self.assertIn('href="/ir?portal=Bumeran&amp;q=jefe&amp;pais=PE"', body)
        _, robots = self.req("/robots.txt")
        self.assertIn("Disallow: /ir", robots)


if __name__ == "__main__":
    unittest.main()
