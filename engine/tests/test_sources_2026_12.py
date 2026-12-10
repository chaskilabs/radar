"""Sources added 2026-12-03: Pinpoint, Solides, BambooHR, HiringRoom; detail_window, title_company and
Common Crawl slug rules for them. Saved fixtures only, no network."""
import json
import os
import unittest

import discover
from classify import eligible_for
from policy import SOURCE_POLICY
from sources import REGISTRY, pinpoint, solides, bamboohr, hiringroom
from sources.common import detail_window, title_company

FX = os.path.join(os.path.dirname(__file__), "fixtures")


def raw(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return f.read()


class FakeClient:
    """URL -> (status, body str). A key ending in * matches by prefix. Records (method, url)."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def _get(self, url, method="GET"):
        self.calls.append((method, url))
        for key, val in self.routes.items():
            if url == key or (key.endswith("*") and url.startswith(key[:-1])):
                return val
        return 404, None

    def get_json(self, url):
        s, b = self._get(url)
        if s != 200:
            return s, None
        try:
            return s, json.loads(b)
        except ValueError:
            return -4, None

    def get_text(self, url, accept=None):
        return self._get(url)

    def request(self, url, method="GET", data=None, headers=None):
        s, b = self._get(url, method)
        return s, (b.encode("utf-8") if isinstance(b, str) else b)


class Registry(unittest.TestCase):
    def test_registered_with_policy(self):
        for name in ("pinpoint", "solides", "bamboohr", "hiringroom"):
            self.assertIn(name, REGISTRY)
            self.assertIn(name, SOURCE_POLICY)
        self.assertEqual(SOURCE_POLICY["bamboohr"]["distribution"], "link_only")
        self.assertEqual(SOURCE_POLICY["hiringroom"]["distribution"], "link_only")
        self.assertEqual(SOURCE_POLICY["solides"]["distribution"], "full")
        self.assertEqual(SOURCE_POLICY["pinpoint"]["distribution"], "full")


class Helpers(unittest.TestCase):
    def test_detail_window_rotates_and_covers(self):
        items = list(range(10))
        seen = set()
        for hour in range(5):
            w = detail_window(items, 3, now=hour * 3600)
            self.assertEqual(len(w), 3)
            seen.update(w)
        self.assertEqual(seen, set(items))
        self.assertEqual(detail_window(items, 20), items)
        self.assertEqual(detail_window(items, 0), [])
        self.assertEqual(detail_window(items, 3, now=7 * 3600, rotate=False), [0, 1, 2])

    def test_title_company(self):
        self.assertEqual(title_company("<title>Jobs at SafetyWing | SafetyWing Careers</title>"), "SafetyWing")
        self.assertEqual(title_company("<title>Acme - Careers</title>"), "Acme")
        self.assertIsNone(title_company("<title>Careers</title>"))
        self.assertIsNone(title_company("no title"))

    def test_commoncrawl_slugs(self):
        f = discover.slug_from_surt
        self.assertEqual(f("bamboohr", "com,bamboohr,amii)/careers/251")[0], "amii")
        self.assertIsNone(f("bamboohr", "com,bamboohr,documentation)/x"))
        self.assertEqual(f("solides", "br,com,solides,vagas,paraibunaembalagens)/vaga/1")[0], "paraibunaembalagens")
        self.assertIsNone(f("solides", "br,com,solides,vagas,auth)/login"))
        self.assertIsNone(f("solides", "br,com,solides,vagas)/"))
        self.assertEqual(f("pinpoint", "com,pinpointhq,safetywing)/en")[0], "safetywing")
        self.assertEqual(f("hiringroom", "com,hiringroom,kpmgperu)/jobs")[0], "kpmgperu")
        self.assertEqual(f("recruitee", "com,recruitee,bunq)/")[0], "bunq")  # old rule unchanged


class Pinpoint(unittest.TestCase):
    URL = "https://safetywing.pinpointhq.com/postings.json"

    def test_fetch_normalize(self):
        c = FakeClient({self.URL: (200, raw("pinpoint_safetywing.json"))})
        jobs = pinpoint.fetch("safetywing", c)
        self.assertEqual(len(jobs), 2)
        j = pinpoint.normalize(jobs[0], "safetywing", "SafetyWing")
        self.assertTrue(j["id"].startswith("pinpoint:safetywing:"))
        self.assertEqual(j["workplace"], "remote")
        self.assertEqual(j["distribution"], "full")
        self.assertTrue(j["url"].startswith("https://safetywing.pinpointhq.com/"))
        self.assertIn("SafetyWing", j["description_text"])
        self.assertEqual(j["posted_precision"], "unknown")

    def test_probe(self):
        c = FakeClient({self.URL: (200, raw("pinpoint_safetywing.json")),
                        "https://safetywing.pinpointhq.com/": (200, "<title>Jobs at SafetyWing | SafetyWing Careers</title>")})
        self.assertEqual(pinpoint.probe("safetywing", c), (200, "SafetyWing"))
        self.assertEqual(pinpoint.probe("nope", FakeClient({}))[0], 404)
        c = FakeClient({"https://odd.pinpointhq.com/postings.json": (200, "[]")})
        self.assertEqual(pinpoint.probe("odd", c)[0], 404)


class Solides(unittest.TestCase):
    API = "https://apigw.solides.com.br/jobs/v3/companies/paraibunaembalagens/vacancies?take=25&page=1"

    def test_fetch_normalize(self):
        c = FakeClient({self.API: (200, raw("solides_vacancies.json"))})
        jobs = solides.fetch("paraibunaembalagens", c)
        self.assertEqual(len(jobs), 2)
        self.assertTrue(jobs.complete)
        j = solides.normalize(jobs[0], "paraibunaembalagens")
        self.assertEqual(j["url"], "https://paraibunaembalagens.vagas.solides.com.br/vaga/962436")
        self.assertEqual(j["workplace"], "onsite")
        self.assertEqual(j["posted_precision"], "approx")
        self.assertIn("Sapucaia", j["location_raw"])
        self.assertEqual(j["eligibility_countries"], ["BR"])
        self.assertEqual(j["employment_type"], "CLT")
        self.assertTrue(j["description_text"])
        self.assertFalse(eligible_for(j, "PE"))

    def test_pagination_partial(self):
        body = json.loads(raw("solides_vacancies.json"))
        body["totalPages"] = 3
        c = FakeClient({self.API: (200, json.dumps(body))})  # page 2 answers 404
        jobs = solides.fetch("paraibunaembalagens", c)
        self.assertEqual(len(jobs), 2)
        self.assertFalse(jobs.complete)

    def test_probe_needs_company(self):
        home = "https://paraibunaembalagens.vagas.solides.com.br/"
        c = FakeClient({home: (200, raw("solides_home.html"))})
        st, name = solides.probe("paraibunaembalagens", c)
        self.assertEqual(st, 200)
        self.assertTrue(name.startswith("INDUSTRIA DE PAPEIS"))
        # an unknown company still answers 200, with no company in the page data
        c = FakeClient({"https://zzz.vagas.solides.com.br/": (200, "<html>Vagas de Emprego na undefined</html>")})
        self.assertEqual(solides.probe("zzz", c)[0], 404)


class BambooHR(unittest.TestCase):
    LIST = "https://amii.bamboohr.com/careers/list"

    def routes(self):
        return {self.LIST: (200, raw("bamboohr_list.json")),
                "https://amii.bamboohr.com/careers/251/detail": (200, raw("bamboohr_detail.json"))}

    def test_fetch_normalize_link_only(self):
        c = FakeClient(self.routes())
        jobs = bamboohr.fetch("amii", c, details=5)
        self.assertEqual(len(jobs), 2)
        by_id = {x["id"]: x for x in jobs}
        self.assertIn("_detail", by_id["251"])
        j = bamboohr.normalize(by_id["251"], "amii", "Amii")
        self.assertEqual(j["distribution"], "link_only")
        self.assertEqual(j["description_text"], "")
        self.assertIsNone(j.get("salary_min"))
        self.assertEqual(j["url"], "https://amii.bamboohr.com/careers/251")
        self.assertEqual(j["posted_precision"], "approx")
        self.assertIn("Edmonton", j["location_raw"])
        self.assertEqual(j["workplace"], "hybrid")  # locationType "2"
        self.assertIn("CA", j["eligibility_countries"])
        # no detail: still a job from the listing
        j2 = bamboohr.normalize(by_id["252"], "amii")
        self.assertEqual(j2["posted_precision"], "unknown")

    def test_probe(self):
        self.assertEqual(bamboohr.probe("amii", FakeClient(self.routes()))[0], 200)
        # unknown tenant: redirected to the marketing site (HTML, not JSON)
        c = FakeClient({"https://nope.bamboohr.com/careers/list": (200, "<html>BambooHR</html>")})
        self.assertEqual(bamboohr.probe("nope", c)[0], 404)


class HiringRoom(unittest.TestCase):
    BASE = "https://kpmgperu.hiringroom.com"

    def routes(self):
        return {self.BASE + "/jobs": (200, raw("hiringroom_listing.html")),
                self.BASE + "/jobs/getVacanciesForPortal/2": (200, raw("hiringroom_page2.json")),
                self.BASE + "/jobs/get_vacancy/6b0d87ed87f53825662e0278": (200, raw("hiringroom_vacancy.html"))}

    def test_fetch_pages_details(self):
        c = FakeClient(self.routes())
        jobs = hiringroom.fetch("kpmgperu", c, details=1)
        self.assertEqual(len(jobs), 3)
        self.assertTrue(jobs.complete)
        self.assertIn(("POST", self.BASE + "/jobs/getVacanciesForPortal/2"), c.calls)
        first = [x for x in jobs if x["id"] == "6b0d87ed87f53825662e0278"][0]
        self.assertIn("KPMG", first["_desc"])
        self.assertEqual(first["company"], "KPMG en Perú")
        j = hiringroom.normalize(first, "kpmgperu")
        self.assertEqual(j["distribution"], "link_only")
        self.assertEqual(j["description_text"], "")
        self.assertEqual(j["workplace"], "hybrid")
        self.assertEqual(j["eligibility_countries"], ["PE"])
        self.assertTrue(eligible_for(j, "PE"))
        self.assertEqual(j["url"], self.BASE + "/jobs/get_vacancy/6b0d87ed87f53825662e0278")

    def test_missing_page_is_partial(self):
        r = self.routes()
        del r[self.BASE + "/jobs/getVacanciesForPortal/2"]
        jobs = hiringroom.fetch("kpmgperu", FakeClient(r), details=0)
        self.assertEqual(len(jobs), 2)
        self.assertFalse(jobs.complete)

    def test_probe(self):
        st, name = hiringroom.probe("kpmgperu", FakeClient(self.routes()))
        self.assertEqual((st, name), (200, "KPMG en Perú"))
        c = FakeClient({"https://x.hiringroom.com/jobs": (200, "<html>landing</html>")})
        self.assertEqual(hiringroom.probe("x", c)[0], 404)


class HiringRoomPortal(unittest.TestCase):
    """New template: /jobs redirects to /portal; /portal/jobs?page=n carries a JSON-LD ItemList."""
    BASE = "https://axionlog.hiringroom.com"
    NOW = "2026-12-05T12:00:00Z"

    def routes(self):
        return {self.BASE + "/jobs": (200, "<html><title>Axionlog | Portal externo</title></html>"),
                self.BASE + "/portal/jobs?page=1": (200, raw("hiringroom_portal_p1.html")),
                self.BASE + "/portal/jobs?page=2": (200, raw("hiringroom_portal_p2.html"))}

    def test_fetch_pages(self):
        c = FakeClient(self.routes())
        jobs = hiringroom._fetch_portal("axionlog", c, now=self.NOW)
        # 12 listed, the OTR DRIVER posting has validThrough 2025-08-30: dropped
        self.assertEqual(len(jobs), 11)
        self.assertTrue(jobs.complete)
        self.assertNotIn("OTR DRIVER", [x["title"] for x in jobs])
        self.assertNotIn(("GET", self.BASE + "/portal/jobs?page=3"), c.calls)
        by_id = {x["id"]: x for x in jobs}
        mx = by_id["6ada3ee4247d830262b22320"]
        self.assertEqual(mx["title"], "Supervisor de almacén")
        self.assertEqual(mx["company"], "Axionlog")
        j = hiringroom.normalize(mx, "axionlog")
        self.assertEqual(j["distribution"], "link_only")
        self.assertEqual(j["description_text"], "")
        self.assertEqual(j["eligibility_countries"], ["MX"])
        self.assertEqual(j["posted_precision"], "approx")
        self.assertTrue(j["posted_at"].startswith("2026-10-22"))
        self.assertEqual(j["url"], self.BASE + "/jobs/get_vacancy/6ada3ee4247d830262b22320")
        pe = hiringroom.normalize(by_id["64cd47dfddaa31581f15ff2c"], "axionlog")
        self.assertEqual(pe["eligibility_countries"], ["PE"])

    def test_fetch_falls_back_to_portal(self):
        jobs = hiringroom.fetch("axionlog", FakeClient(self.routes()))
        self.assertGreaterEqual(len(jobs), 11)

    def test_missing_page_is_partial(self):
        r = self.routes()
        del r[self.BASE + "/portal/jobs?page=2"]
        jobs = hiringroom._fetch_portal("axionlog", FakeClient(r), now=self.NOW)
        self.assertEqual(len(jobs), 9)
        self.assertFalse(jobs.complete)

    def test_probe(self):
        self.assertEqual(hiringroom.probe("axionlog", FakeClient(self.routes())), (200, "Axionlog"))
        # neither template: not a board
        c = FakeClient({"https://x.hiringroom.com/jobs": (200, "<html>landing</html>"),
                        "https://x.hiringroom.com/portal/jobs?page=1": (200, "<html>no list</html>")})
        self.assertEqual(hiringroom.probe("x", c)[0], 404)

    def test_empty_board_is_complete(self):
        page = ('<script type="application/ld+json">{"@type":"ItemList","numberOfItems":0,'
                '"itemListElement":[]}</script>')
        c = FakeClient({self.BASE + "/portal/jobs?page=1": (200, page)})
        jobs = hiringroom._fetch_portal("axionlog", c)
        self.assertEqual((len(jobs), jobs.complete), (0, True))


class WorkableFeedGzipSniff(unittest.TestCase):
    def test_gzip_without_header_is_decompressed(self):
        import gzip
        import io
        from sources import workable_feed
        data = gzip.compress(raw("workable_feed.xml").encode("utf-8"))

        class Resp(io.BytesIO):
            headers = {}  # no Content-Encoding: served as application/gzip

        class Client:
            def open_stream(self, url, headers=None):
                return Resp(data)

        _, stream, ok = workable_feed.open_feed(Client())
        reader = workable_feed.FeedReader(stream)
        recs = list(reader)
        self.assertTrue(ok)
        self.assertTrue(recs)
        self.assertTrue(reader.complete)


if __name__ == "__main__":
    unittest.main()
