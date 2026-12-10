"""Company career sites read through schema.org JobPosting (source "jsonld"). Saved synthetic fixtures
modeled on niuro.io's structure; no network: a net.Client whose transport is a route table, so robots.txt
handling is the real one."""
import json
import os
import unittest
from unittest import mock

import crawl
import db as dbm
from net import Body, Client, FetchError
from policy import SOURCE_POLICY
from sources import REGISTRY, jsonld, jsonld_site

FX = os.path.join(os.path.dirname(__file__), "fixtures")
SITE = "https://acme-talent.example"
SLUG = "acme-talent.example"
NOW = "2026-12-04T12:00:00Z"


def raw(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return f.read()


class RoutedClient(Client):
    """The real Client (robots.txt, pacing logic) over a route table instead of the network.
    routes: url -> (status, text). Unknown URLs answer 404. Every transport call is recorded."""

    def __init__(self, routes, **kw):
        super().__init__(min_interval=0, **kw)
        self.routes, self.calls = dict(routes), []

    def _raw(self, url, method="GET", data=None, headers=None):
        self.calls.append(url)
        self.requests += 1
        st, text = self.routes.get(url, (404, None))
        if text is None:
            return st, None
        b = Body(text.encode("utf-8"))
        b.content_type = "text/html; charset=utf-8"
        return st, b

    def pages(self):
        return [u for u in self.calls if "/jobs/" in u]


def site_routes(**over):
    r = {
        SITE + "/robots.txt": (200, "User-agent: *\nContent-Signal: search=yes, ai-train=no\nAllow: /\n"
                                    "Disallow: /cdn-cgi/\nDisallow: /jobs/private5/\n"),
        SITE + "/sitemap-jobs.xml": (200, raw("jsonld_sitemap.xml")),
        SITE + "/jobs/remote1/": (200, raw("jsonld_job_remote.html")),
        SITE + "/jobs/graph2/": (200, raw("jsonld_job_graph.html")),
        SITE + "/jobs/expired3/": (200, raw("jsonld_job_expired.html")),
        SITE + "/jobs/gone4/": (404, None),
        SITE + "/jobs/private5/": (200, raw("jsonld_job_remote.html")),
    }
    r.update(over)
    return r


def add_board(con, sitemap=True, listing=SITE + "/jobs/", pattern=None, kind="recruiter", max_pages=200):
    slug, cfg = jsonld_site.make_config(listing, SITE + "/sitemap-jobs.xml" if sitemap else None, pattern, max_pages)
    with con:
        dbm.save_company(con, "jsonld", slug, "found", 200, None, None, "Acme Talent")
        con.execute("UPDATE companies SET config=? WHERE ats='jsonld' AND slug=?", (json.dumps(cfg), slug))
        dbm.set_board_kind(con, "jsonld", slug, kind)
    return slug


class Parsing(unittest.TestCase):
    def test_graph_list_type_trailing_comma_and_escaped_html(self):
        ld = jsonld.job_posting(raw("jsonld_job_graph.html"))
        self.assertEqual(ld["title"], "Backend Engineer &amp; API Lead")
        self.assertEqual(jsonld.salary(ld), (4000.0, 5500.0, "USD", "month"))
        self.assertIn("Build APIs in Go.", jsonld.description(ld))
        self.assertIn("- 5 years of experience", jsonld.description(ld))

    def test_top_level_array(self):
        found = jsonld.postings(raw("jsonld_job_expired.html"))
        self.assertEqual([p["title"] for p in found], ["Old Role"])

    def test_broken_json_comment_newline_trailing_commas_and_escaped_block(self):
        page = raw("jsonld_job_broken.html")
        ld = jsonld.job_posting(page)
        self.assertEqual(ld["title"], "QA Analyst")
        self.assertEqual(ld["applicantLocationRequirements"], ["PE", "CO"])
        self.assertEqual(jsonld.remote(ld), "remote")  # jobLocationType as a list
        self.assertEqual(jsonld.organization_name(page), "Initech")  # &quot;-escaped block

    def test_nested_and_item_lists(self):
        self.assertEqual(len(jsonld.postings(raw("jsonld_listing_embedded.html"))), 3)
        urls = jsonld.item_list_urls(raw("jsonld_listing_itemlist.html"))
        self.assertEqual(urls[:2], [SITE + "/jobs/remote1/", SITE + "/jobs/graph2/"])
        self.assertEqual(jsonld.postings("<html>no ld</html>"), [])
        self.assertIsNone(jsonld.job_posting('<script type="application/ld+json">{"@type": "Person"}</script>'))

    def test_salary_shapes(self):
        self.assertEqual(jsonld.salary({"baseSalary": {"currency": "eur", "value": {"value": 30, "unitText": "HOUR"}}}),
                         (30.0, 30.0, "EUR", "hour"))
        self.assertIsNone(jsonld.salary({"baseSalary": {"value": {"minValue": 1, "unitText": "WEEK"}}}))
        self.assertIsNone(jsonld.salary({"baseSalary": "competitive"}))
        self.assertEqual(jsonld.salary({"baseSalary": {"currency": "USD", "value": 90000, "unitText": "YEAR"}}),
                         (90000.0, 90000.0, "USD", "year"))


class Normalize(unittest.TestCase):
    def test_remote_with_applicant_countries(self):
        r = jsonld_site.raw_for_page(SITE + "/jobs/remote1/", raw("jsonld_job_remote.html"))
        j = jsonld_site.normalize(r, SLUG, "Acme Talent")
        self.assertEqual(j["id"], "jsonld:acme-talent.example:jobs/remote1")
        self.assertEqual(j["workplace"], "remote")
        self.assertEqual(j["eligibility_scope"], "countries")
        self.assertEqual(j["eligibility_countries"], ["AR", "CL", "MX", "PE"])
        self.assertEqual(j["posted_at"], "2026-12-01T13:35:31Z")
        self.assertEqual(j["posted_precision"], "exact")
        self.assertEqual(j["company_name"], "Acme Talent")
        self.assertEqual(j["url"], SITE + "/jobs/remote1/")
        self.assertEqual(j["apply_url"], "https://app.acme-talent.example/jobs/remote1")
        self.assertEqual(j["source_label"], SOURCE_POLICY["jsonld"]["label"])
        self.assertEqual(j["distribution"], "full")

    def test_graph_onsite_salary_country_code(self):
        r = jsonld_site.raw_for_page(SITE + "/jobs/graph2/", raw("jsonld_job_graph.html"))
        j = jsonld_site.normalize(r, SLUG, "Acme Talent")
        self.assertEqual(j["title"], "Backend Engineer & API Lead")
        self.assertEqual(j["company_name"], "Globex")  # hiringOrganization wins over the board name
        self.assertEqual(j["employment_type"], "Full-time, Contractor")
        self.assertEqual((j["salary_min"], j["salary_max"], j["salary_currency"], j["salary_period"]),
                         (4000.0, 5500.0, "USD", "month"))
        self.assertEqual(j["location_raw"], "Santiago, Chile")  # a short region next to a country is dropped
        self.assertEqual(j["eligibility_countries"], ["CL"])
        self.assertEqual(j["posted_precision"], "approx")  # a day only
        self.assertEqual(j["apply_url"], "https://globex.example/apply?job=graph2")
        self.assertNotIn("&lt;", j["description_text"])

    def test_country_codes_and_office_kept_out_of_remote_scope(self):
        ld = jsonld.job_posting(raw("jsonld_job_broken.html"))
        j = jsonld_site.normalize({"id": "x", "url": SITE + "/x", "ld": ld}, SLUG)
        self.assertEqual(j["workplace"], "remote")
        self.assertEqual(j["eligibility_countries"], ["CO", "PE"])
        self.assertIn("Lima, Peru", j["location_raw"])  # shown, not classified

    def test_valid_through(self):
        past = {"ld": {"validThrough": "2025-02-01"}}
        self.assertTrue(jsonld_site.expired(past, NOW))
        self.assertFalse(jsonld_site.expired({"ld": {"validThrough": "2026-12-04"}}, NOW))  # through end of day
        self.assertFalse(jsonld_site.expired({"ld": {"validThrough": "2099-01-01T00:00:00Z"}}, NOW))
        self.assertFalse(jsonld_site.expired({"ld": {"validThrough": "soon"}}, NOW))
        self.assertFalse(jsonld_site.expired({"ld": {}}, NOW))


class Hosts(unittest.TestCase):
    BLOCKED = ["https://www.linkedin.com/jobs/", "https://pe.indeed.com/jobs?q=x", "https://www.computrabajo.com.pe/",
               "https://www.bumeran.com.pe/empleos.html", "https://www.getonbrd.com/jobs", "https://acme.gupy.io/",
               "https://acme.breezy.hr/", "https://acme.buk.cl/trabaja-con-nosotros", "https://acme.factorialhr.com/",
               "https://lnkd.in/abc"]

    def test_blocked_hosts_refused(self):
        for u in self.BLOCKED:
            self.assertTrue(jsonld_site.is_blocked(u), u)
            with self.assertRaises(jsonld_site.BlockedHost):
                jsonld_site.make_config(u)
        with self.assertRaises(jsonld_site.BlockedHost):
            jsonld_site.make_config(SITE + "/jobs/", "https://www.linkedin.com/sitemap.xml")
        self.assertFalse(jsonld_site.is_blocked("https://niuro.io/jobs/"))
        self.assertFalse(jsonld_site.is_blocked("https://bukowski.example/"))  # labels, not substrings

    def test_blocked_board_config_never_fetched(self):
        con = dbm.connect(":memory:")
        with con:
            dbm.save_company(con, "jsonld", "linkedin.com", "found")
            con.execute("UPDATE companies SET config=? WHERE slug='linkedin.com'",
                        (json.dumps({"listing": "https://www.linkedin.com/jobs/"}),))
        c = RoutedClient({})
        with self.assertRaises(jsonld_site.BlockedHost):
            jsonld_site.fetch("linkedin.com", c, con=con)
        self.assertEqual(c.calls, [])

    def test_other_hosts_in_sitemap_are_not_fetched(self):
        con = dbm.connect(":memory:")
        add_board(con)
        c = RoutedClient(site_routes())
        jsonld_site.fetch(SLUG, c, con=con, now=NOW)
        self.assertFalse([u for u in c.calls if "linkedin" in u or "other-site" in u])

    def test_source_never_turns_robots_off(self):
        with open(jsonld_site.__file__, encoding="utf-8") as f:
            self.assertNotIn("respect_robots", f.read())


class Fetch(unittest.TestCase):
    def setUp(self):
        self.con = dbm.connect(":memory:")
        add_board(self.con)

    def test_sitemap_mode(self):
        c = RoutedClient(site_routes())
        b = jsonld_site.fetch(SLUG, c, con=self.con, now=NOW)
        self.assertTrue(b.complete)
        self.assertEqual(sorted(r["id"] for r in b), ["jobs/graph2", "jobs/remote1"])  # expired and 404 left out
        self.assertNotIn(SITE + "/jobs/", c.calls)  # the index page next to its children is dropped
        self.assertNotIn(SITE + "/jobs/private5/", c.calls)  # robots.txt disallows it
        self.assertEqual(c.calls[0], SITE + "/robots.txt")
        n = self.con.execute("SELECT COUNT(*) FROM site_pages").fetchone()[0]
        self.assertEqual(n, 5)  # remote1, graph2, expired3, gone4, private5 (blocked)

    def test_unchanged_pages_not_fetched_again_and_raw_identical(self):
        b1 = jsonld_site.fetch(SLUG, RoutedClient(site_routes()), con=self.con, now=NOW)
        c = RoutedClient(site_routes())
        b2 = jsonld_site.fetch(SLUG, c, con=self.con, now="2026-12-04T18:00:00Z")
        self.assertEqual([u for u in c.pages() if u.endswith("/")], [])  # nothing re-fetched
        key = lambda r: r["id"]
        self.assertEqual([crawl.raw_hash(r) for r in sorted(b1, key=key)],
                         [crawl.raw_hash(r) for r in sorted(b2, key=key)])

    def test_lastmod_change_and_age_trigger_refetch(self):
        jsonld_site.fetch(SLUG, RoutedClient(site_routes()), con=self.con, now=NOW)
        sm = raw("jsonld_sitemap.xml").replace("2026-12-01", "2026-12-04")
        c = RoutedClient(site_routes(**{SITE + "/sitemap-jobs.xml": (200, sm)}))
        jsonld_site.fetch(SLUG, c, con=self.con, now="2026-12-04T13:00:00Z")
        self.assertEqual(c.pages(), [SITE + "/jobs/graph2/"])
        c = RoutedClient(site_routes(**{SITE + "/sitemap-jobs.xml": (200, sm)}))  # 4 days later: pages
        # without lastmod are re-read, the 404 re-checked
        jsonld_site.fetch(SLUG, c, con=self.con, now="2026-12-08T13:00:00Z")
        # graph2 keeps its lastmod: not re-read; private5 stays blocked by robots (checked locally, no request)
        self.assertEqual(sorted(c.pages()), [SITE + "/jobs/expired3/", SITE + "/jobs/gone4/", SITE + "/jobs/remote1/"])

    def test_page_cap_new_first_rest_next_run(self):
        c = RoutedClient(site_routes())
        b = jsonld_site.fetch(SLUG, c, con=self.con, now=NOW, max_pages=1)
        self.assertEqual(len(c.pages()), 1)
        self.assertTrue(b.complete)  # unfetched pages are not stored jobs yet: closing the rest stays right
        c2 = RoutedClient(site_routes())
        jsonld_site.fetch(SLUG, c2, con=self.con, now=NOW, max_pages=1)
        self.assertEqual(len(c2.pages()), 1)
        self.assertNotEqual(c.pages(), c2.pages())

    def test_server_error_keeps_stored_copy(self):
        jsonld_site.fetch(SLUG, RoutedClient(site_routes()), con=self.con, now=NOW)
        sm = raw("jsonld_sitemap.xml").replace("2026-12-01", "2026-12-05")
        c = RoutedClient(site_routes(**{SITE + "/sitemap-jobs.xml": (200, sm), SITE + "/jobs/graph2/": (503, None)}))
        b = jsonld_site.fetch(SLUG, c, con=self.con, now="2026-12-04T13:00:00Z")
        self.assertIn("jobs/graph2", [r["id"] for r in b])

    def test_sitemap_failure_raises_and_empty_sitemap_is_partial(self):
        with self.assertRaises(FetchError) as cm:
            jsonld_site.fetch(SLUG, RoutedClient(site_routes(**{SITE + "/sitemap-jobs.xml": (404, None)})),
                              con=self.con, now=NOW)
        self.assertEqual(cm.exception.status, 404)
        empty = '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>'
        b = jsonld_site.fetch(SLUG, RoutedClient(site_routes(**{SITE + "/sitemap-jobs.xml": (200, empty)})),
                              con=self.con, now=NOW)
        self.assertFalse(b.complete)

    def test_sitemap_index(self):
        part1 = '<urlset><url><loc>https://acme-talent.example/jobs/remote1/</loc></url></urlset>'
        c = RoutedClient(site_routes(**{SITE + "/sitemap-jobs.xml": (200, raw("jsonld_sitemap_index.xml")),
                                        SITE + "/sitemap-jobs-1.xml": (200, part1),
                                        SITE + "/sitemap-jobs-2.xml": (500, None)}))
        b = jsonld_site.fetch(SLUG, c, con=self.con, now=NOW)
        self.assertEqual([r["id"] for r in b], ["jobs/remote1"])
        self.assertFalse(b.complete)  # a child failed: close nothing

    def test_listing_itemlist(self):
        con = dbm.connect(":memory:")
        add_board(con, sitemap=False)
        c = RoutedClient(site_routes(**{SITE + "/jobs/": (200, raw("jsonld_listing_itemlist.html"))}))
        b = jsonld_site.fetch(SLUG, c, con=con, now=NOW)
        self.assertEqual(sorted(r["id"] for r in b), ["jobs/graph2", "jobs/remote1"])
        self.assertFalse([u for u in c.calls if "indeed" in u or "ignored" in u])

    def test_listing_links(self):
        con = dbm.connect(":memory:")
        add_board(con, sitemap=False)
        c = RoutedClient(site_routes(**{SITE + "/jobs/": (200, raw("jsonld_listing_links.html"))}))
        b = jsonld_site.fetch(SLUG, c, con=con, now=NOW)
        self.assertEqual(sorted(r["id"] for r in b), ["jobs/graph2", "jobs/remote1"])
        self.assertFalse([u for u in c.calls if "computrabajo" in u or u.endswith("/about/")])

    def test_listing_embedded_postings(self):
        con = dbm.connect(":memory:")
        add_board(con, sitemap=False)
        c = RoutedClient(site_routes(**{SITE + "/jobs/": (200, raw("jsonld_listing_embedded.html"))}))
        b = jsonld_site.fetch(SLUG, c, con=con, now=NOW)
        self.assertEqual(c.pages(), [SITE + "/jobs/"])  # one request: the listing
        ids = sorted(r["id"] for r in b)
        self.assertEqual(len(ids), 2)  # the expired one is left out
        self.assertIn("jobs/sales-lead", ids)
        jobs = {r["id"]: jsonld_site.normalize(r, SLUG) for r in b}
        self.assertEqual(jobs["jobs/sales-lead"]["eligibility_countries"], ["CO"])
        other = [j for k, j in jobs.items() if k != "jobs/sales-lead"][0]
        self.assertEqual((other["workplace"], other["eligibility_countries"]), ("remote", ["CO"]))

    def test_check_job(self):
        c = RoutedClient(site_routes())
        self.assertTrue(jsonld_site.check_job(SITE + "/jobs/remote1/", SLUG, c))
        self.assertFalse(jsonld_site.check_job(SITE + "/jobs/gone4/", SLUG, c))
        self.assertFalse(jsonld_site.check_job(SITE + "/jobs/expired3/", SLUG, c))
        self.assertIsNone(jsonld_site.check_job("https://other-site.example/jobs/x1/", SLUG, c))


class CrawlBoard(unittest.TestCase):
    """End to end through crawl.crawl_board: config from companies, expiry like other complete sources."""

    def run_board(self, con, routes, now):
        with mock.patch.object(jsonld_site, "now_iso", return_value=now), \
                mock.patch.object(crawl, "now_iso", return_value=now):
            return crawl.crawl_board(con, RoutedClient(routes), "jsonld", SLUG, "Acme Talent", log=lambda m: None)

    def open_ids(self, con):
        return sorted(r[0] for r in con.execute("SELECT id FROM jobs WHERE is_open=1"))

    def test_expiry(self):
        con = dbm.connect(":memory:")
        add_board(con)
        self.assertEqual(self.run_board(con, site_routes(), "2026-12-04T12:00:00Z"), 2)
        self.assertEqual(self.open_ids(con), ["jsonld:acme-talent.example:jobs/graph2",
                                              "jsonld:acme-talent.example:jobs/remote1"])
        # graph2 dropped from the sitemap: closes at once; remote1 now answers 410: closes too
        sm = raw("jsonld_sitemap.xml").replace("<url><loc>https://acme-talent.example/jobs/graph2/</loc>"
                                               "<lastmod>2026-12-01</lastmod></url>", "")
        routes = site_routes(**{SITE + "/sitemap-jobs.xml": (200, sm), SITE + "/jobs/remote1/": (410, None)})
        self.run_board(con, routes, "2026-12-08T12:00:00Z")  # 4 days later: remote1 is re-read
        self.assertEqual(self.open_ids(con), [])
        row = con.execute("SELECT crawl_status, jobs_count FROM companies WHERE ats='jsonld'").fetchone()
        self.assertEqual(row, ("ok", 0))

    def test_registered(self):
        self.assertIs(REGISTRY["jsonld"], jsonld_site)
        self.assertEqual(SOURCE_POLICY["jsonld"]["distribution"], "full")
        self.assertGreaterEqual(SOURCE_POLICY["jsonld"]["min_interval_s"], 2.0)

    def test_add_site_stores_config_and_recruiter_kind(self):
        con = dbm.connect(":memory:")
        routes = site_routes(**{SITE + "/jobs/": (200, raw("jsonld_listing_itemlist.html") +
                                                  '<script type="application/ld+json">{"@type":"Organization",'
                                                  '"name":"Acme Talent"}</script>')})
        slug = crawl.add_jsonld_site(con, RoutedClient(routes), SITE + "/jobs/", SITE + "/sitemap-jobs.xml",
                                     recruiter=True, log=lambda m: None)
        self.assertEqual(slug, SLUG)
        status, board_name, kind, cfg = con.execute(
            "SELECT status, board_name, kind, config FROM companies WHERE ats='jsonld'").fetchone()
        self.assertEqual((status, board_name, kind), ("found", "Acme Talent", "recruiter"))
        self.assertEqual(json.loads(cfg)["sitemap"], SITE + "/sitemap-jobs.xml")
        with self.assertRaises(jsonld_site.BlockedHost):
            crawl.add_jsonld_site(con, RoutedClient({}), "https://www.bumeran.com.pe/empleos.html")
        with self.assertRaises(ValueError):
            dbm.set_board_kind(con, "jsonld", SLUG, "agency")


if __name__ == "__main__":
    unittest.main()
