"""Oracle HCM Candidate Experience (source "oracle_ce"). Synthetic JSON shaped like the public API (no copies of
real responses), served through the real net.Client over a route table, so robots.txt handling is the real one."""
import json
import unittest
from unittest import mock

import crawl
import db as dbm
from net import Body, Client, safe_url
from policy import SOURCE_POLICY
from sources import REGISTRY, oracle_ce

HOST = "acme.fa.us2.oraclecloud.com"
SITE = "CX_9"
SLUG = f"{HOST}/{SITE}"


def req(i, title, posted="2026-12-01", loc="LIMA, Peru", cc="PE", wp=None, secondary=()):
    return {"Id": str(i), "Title": title, "PostedDate": posted, "PrimaryLocation": loc,
            "PrimaryLocationCountry": cc, "WorkplaceTypeCode": wp, "WorkplaceType": "", "OrganizationId": 77,
            "ShortDescriptionStr": "Short teaser", "Distance": 123.0 + i, "Relevancy": 10.0,
            "secondaryLocations": list(secondary)}


def list_page(rows, total, wp_facet=None):
    search = {"TotalJobsCount": total, "requisitionList": rows,
              "organizationsFacet": [{"Id": 77, "Name": "ACME BANCO S.A.", "TotalCount": total}],
              "workplaceTypesFacet": wp_facet or []}
    return json.dumps({"items": [search], "count": 1, "hasMore": False})


def detail(i, title, desc="<p>Rol en <b>Lima</b>. Requisitos: SQL.</p>", wp=None, posted="2026-12-01T15:30:00+00:00",
           secondary=()):
    return json.dumps({"items": [{
        "Id": str(i), "Title": title, "ExternalPostedStartDate": posted, "JobSchedule": "Tiempo completo",
        "JobFunction": "Tecnologia", "ExternalDescriptionStr": desc, "ExternalQualificationsStr": "<ul><li>Python</li></ul>",
        "PrimaryLocation": "LIMA, Peru", "PrimaryLocationCountry": "PE", "WorkplaceTypeCode": wp,
        "ExternalContactEmail": "not-kept@example.com", "secondaryLocations": list(secondary),
        "workLocation": [{"TownOrCity": None, "Country": None}]}]})


EMPTY = json.dumps({"items": [], "count": 0, "hasMore": False})


class RoutedClient(Client):
    """The real Client over a route table. Unknown URLs answer 404. Every transport call is recorded."""

    def __init__(self, routes, **kw):
        super().__init__(min_interval=0, **kw)
        self.routes = {safe_url(k): v for k, v in routes.items()}
        self.calls = []

    def _raw(self, url, method="GET", data=None, headers=None):
        self.calls.append(url)
        self.requests += 1
        st, text = self.routes.get(url, (404, None))
        if text is None:
            return st, None
        b = Body(text.encode("utf-8"))
        b.content_type = "application/json"
        return st, b

    def details(self):
        return [u for u in self.calls if "recruitingCEJobRequisitionDetails" in u]


def routes(rows=None, total=None, details=None, wp_facet=None, page=2):
    """Board with `rows` split into pages of `page` (PAGE is patched to `page`)."""
    rows = rows if rows is not None else [
        req(1, "Analista de Datos"), req(2, "Jefe Zonal Banca Empresa", loc="Peru"),
        req(3, "Desarrollador Backend", wp="ORA_REMOTE",
            secondary=[{"Name": "Bogota, Colombia", "CountryCode": "CO"}]),
    ]
    total = len(rows) if total is None else total
    r = {f"https://{HOST}/robots.txt": (404, None)}
    for k in range(0, max(total, 1), page):
        r[oracle_ce.list_url(SLUG, k, page)] = (200, list_page(rows[k:k + page], total, wp_facet))
    for x in rows:
        d = (details or {}).get(x["Id"])
        r[oracle_ce.detail_url(SLUG, x["Id"])] = d if d is not None else (
            200, detail(x["Id"], x["Title"], wp=x["WorkplaceTypeCode"], secondary=x["secondaryLocations"]))
    return r


class Slug(unittest.TestCase):
    def test_parts_and_urls(self):
        self.assertEqual(oracle_ce.parts(SLUG), (HOST, SITE))
        for bad in ("evil.example.com/CX_1", f"{HOST}/CX 1", HOST, f"{HOST}/a;b", "x.oraclecloud.com.evil.io/CX_1"):
            with self.assertRaises(ValueError):
                oracle_ce.parts(bad)
        with self.assertRaises(ValueError):
            oracle_ce.detail_url(SLUG, '1",siteNumber=X')
        self.assertEqual(oracle_ce.job_url(SLUG, "42"),
                         f"https://{HOST}/hcmUI/CandidateExperience/es/sites/{SITE}/job/42")
        u = oracle_ce.list_url(SLUG, 50, 25)
        self.assertIn("finder=findReqs;siteNumber=CX_9,", u)
        self.assertIn("limit=25,offset=50,sortBy=POSTING_DATES_DESC", u)

    def test_registered_with_policy(self):
        self.assertIs(REGISTRY["oracle_ce"], oracle_ce)
        pol = SOURCE_POLICY["oracle_ce"]
        self.assertEqual(pol["distribution"], "full")
        self.assertGreaterEqual(pol["min_interval_s"], 2.0)
        self.assertEqual(crawl.host_key("oracle_ce", SLUG), "oracle_ce:" + HOST)


class Fetch(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(oracle_ce, "PAGE", 2)
        p.start()
        self.addCleanup(p.stop)

    def test_paginates_until_total_and_fetches_details(self):
        c = RoutedClient(routes())
        b = oracle_ce.fetch(SLUG, c)
        self.assertTrue(b.complete)
        self.assertEqual(sorted(r["list"]["Id"] for r in b), ["1", "2", "3"])
        self.assertEqual(len([u for u in c.calls if "recruitingCEJobRequisitions?" in u]), 2)  # 2 pages
        self.assertEqual(len(c.details()), 3)
        r1 = next(r for r in b if r["list"]["Id"] == "1")
        self.assertNotIn("Distance", r1["list"])  # volatile fields never reach the hash
        self.assertNotIn("ExternalContactEmail", r1["detail"])  # only kept detail keys stored
        self.assertEqual(r1["org"], "ACME BANCO S.A.")

    def test_detail_budget(self):
        c = RoutedClient(routes())
        b = oracle_ce.fetch(SLUG, c, details=1)
        self.assertEqual(len(c.details()), 1)
        self.assertEqual(sum(1 for r in b if r["detail"]), 1)
        self.assertEqual(len(b), 3)  # the others still listed, from list fields only

    def test_first_page_failure_raises_later_failure_partial(self):
        from net import FetchError
        r = routes()
        r[oracle_ce.list_url(SLUG, 0, 2)] = (503, None)
        with self.assertRaises(FetchError):
            oracle_ce.fetch(SLUG, RoutedClient(r, retries=0))
        r = routes()
        r[oracle_ce.list_url(SLUG, 2, 2)] = (503, None)
        b = oracle_ce.fetch(SLUG, RoutedClient(r, retries=0))
        self.assertFalse(b.complete)
        self.assertEqual(len(b), 2)

    def test_duplicate_while_paging_is_partial(self):
        rows = [req(1, "A"), req(2, "B"), req(2, "B")]  # list moved while paging: a duplicate, one maybe missed
        b = oracle_ce.fetch(SLUG, RoutedClient(routes(rows=rows)))
        self.assertFalse(b.complete)
        self.assertIn("twice", b.note)

    def test_total_is_only_an_upper_bound(self):
        # TotalJobsCount 5 but the list ends with a short page after 3 rows: complete, no request past the end
        c = RoutedClient(routes(total=5))
        b = oracle_ce.fetch(SLUG, c)
        self.assertTrue(b.complete)
        self.assertEqual(len(b), 3)
        self.assertEqual(len([u for u in c.calls if "recruitingCEJobRequisitions?" in u]), 2)

    def test_missing_detail_is_left_out(self):
        for gone in ((200, EMPTY), (404, None)):
            b = oracle_ce.fetch(SLUG, RoutedClient(routes(details={"2": gone})))
            self.assertEqual(sorted(r["list"]["Id"] for r in b), ["1", "3"])
            self.assertTrue(b.complete)

    def test_robots_respected(self):
        r = routes()
        r[f"https://{HOST}/robots.txt"] = (200, "User-agent: *\nDisallow: /hcmRestApi/\n")
        from net import FetchError
        with self.assertRaises(FetchError) as e:
            oracle_ce.fetch(SLUG, RoutedClient(r))
        self.assertEqual(e.exception.status, -3)

    def test_check_job(self):
        r = routes(details={"2": (200, EMPTY)})
        c = RoutedClient(r)
        self.assertTrue(oracle_ce.check_job(oracle_ce.job_url(SLUG, "1"), SLUG, c))
        self.assertFalse(oracle_ce.check_job(oracle_ce.job_url(SLUG, "2"), SLUG, c))
        self.assertIsNone(oracle_ce.check_job("https://other.example/job/1", SLUG, c))
        r[oracle_ce.detail_url(SLUG, "1")] = (500, None)
        self.assertIsNone(oracle_ce.check_job(oracle_ce.job_url(SLUG, "1"), SLUG, RoutedClient(r, retries=0)))


class Normalize(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(oracle_ce, "PAGE", 2)
        p.start()
        self.addCleanup(p.stop)
        self.jobs = {r["list"]["Id"]: oracle_ce.normalize(r, SLUG, "Acme Banco")
                     for r in oracle_ce.fetch(SLUG, RoutedClient(routes()))}

    def test_fields(self):
        j = self.jobs["1"]
        self.assertEqual(j["id"], f"oracle_ce:{SLUG}:1")
        self.assertEqual(j["title"], "Analista de Datos")
        self.assertEqual(j["company_name"], "Acme Banco")
        self.assertEqual(j["url"], f"https://{HOST}/hcmUI/CandidateExperience/es/sites/{SITE}/job/1")
        self.assertEqual(j["apply_url"], j["url"])
        self.assertEqual(j["posted_at"], "2026-12-01T15:30:00Z")
        self.assertEqual(j["posted_precision"], "exact")
        self.assertEqual(j["department"], "Tecnologia")
        self.assertEqual(j["employment_type"], "Tiempo completo")
        self.assertIn("Lima", j["description_text"])
        self.assertIn("Python", j["description_text"])
        self.assertNotIn("<", j["description_text"])
        self.assertEqual(j["eligibility_countries"], ["PE"])
        self.assertEqual(j["distribution"], "full")
        self.assertEqual(j["source_label"], "Oracle HCM")

    def test_remote_with_secondary_location(self):
        j = self.jobs["3"]
        self.assertEqual(j["workplace"], "remote")
        self.assertIn("Bogota, Colombia", j["location_raw"])
        self.assertIn("CO", j["eligibility_countries"])

    def test_hybrid_and_board_wide_workplace(self):
        rows = [req(1, "A", wp="ORA_HYBRID"), req(2, "B")]
        facet = [{"Id": "ORA_ON_SITE", "Name": "En sitio", "TotalCount": 2}]
        b = oracle_ce.fetch(SLUG, RoutedClient(routes(rows=rows, wp_facet=facet)))
        got = {r["list"]["Id"]: oracle_ce.normalize(r, SLUG)["workplace"] for r in b}
        self.assertEqual(got, {"1": "hybrid", "2": "onsite"})

    def test_list_only_and_org_fallback(self):
        raw = {"list": req(9, "Gerente de Tienda", posted="2026-11-30"), "detail": None, "org": "ACME BANCO S.A.",
               "board_workplace": None}
        j = oracle_ce.normalize(raw, SLUG)
        self.assertEqual(j["company_name"], "ACME BANCO S.A.")
        self.assertEqual(j["posted_at"], "2026-11-30T00:00:00Z")
        self.assertEqual(j["posted_precision"], "approx")
        self.assertEqual(j["description_text"], "Short teaser")


class CrawlBoard(unittest.TestCase):
    """End to end through crawl.crawl_board: detail cache, cheap steady state, expiry like complete sources."""

    def setUp(self):
        p = mock.patch.object(oracle_ce, "PAGE", 2)
        p.start()
        self.addCleanup(p.stop)
        self.con = dbm.connect(":memory:")
        crawl.ensure_company(self.con, "oracle_ce", SLUG, "Acme Banco")

    def run_board(self, r, now, details=None):
        c = RoutedClient(r)
        with mock.patch.object(oracle_ce, "now_iso", return_value=now), \
                mock.patch.object(crawl, "now_iso", return_value=now):
            n = crawl.crawl_board(self.con, c, "oracle_ce", SLUG, "Acme Banco", details=details, log=lambda m: None)
        return n, c

    def open_ids(self):
        return sorted(r[0].rsplit(":", 1)[1] for r in self.con.execute("SELECT id FROM jobs WHERE is_open=1"))

    def test_steady_state_and_expiry(self):
        n, c = self.run_board(routes(), "2026-12-04T12:00:00Z")
        self.assertEqual(n, 3)
        self.assertEqual(len(c.details()), 3)
        self.assertEqual(self.open_ids(), ["1", "2", "3"])
        desc = self.con.execute("SELECT description_text FROM jobs WHERE id=?", (f"oracle_ce:{SLUG}:1",)).fetchone()[0]
        self.assertIn("Requisitos", desc)

        # same list an hour later: no detail requests, jobs only touched
        n, c = self.run_board(routes(), "2026-12-04T13:00:00Z")
        self.assertEqual((n, len(c.details())), (3, 0))
        hashes = self.con.execute("SELECT COUNT(DISTINCT raw_hash) FROM job_sources").fetchone()[0]
        self.assertEqual(hashes, 3)

        # job 2 changed its title in the list: only its detail is fetched again
        rows = [req(1, "Analista de Datos"), req(2, "Jefe Zonal Banca Empresa Norte", loc="Peru"),
                req(3, "Desarrollador Backend", wp="ORA_REMOTE",
                    secondary=[{"Name": "Bogota, Colombia", "CountryCode": "CO"}])]
        n, c = self.run_board(routes(rows=rows), "2026-12-04T14:00:00Z")
        self.assertEqual(len(c.details()), 1)
        self.assertIn("Id=%222%22", c.details()[0])

        # job 3 drops out of the list: closes at once; job 1's detail now says gone: closes too
        rows = rows[:2]
        r = routes(rows=rows)
        n, c = self.run_board(r, "2026-12-12T15:00:00Z")  # 8 days later: every detail is refreshed
        self.assertEqual(self.open_ids(), ["1", "2"])
        r = routes(rows=rows, details={"1": (200, EMPTY)})
        n, c = self.run_board(r, "2026-12-20T16:00:00Z")
        self.assertEqual(self.open_ids(), ["2"])
        row = self.con.execute("SELECT crawl_status, jobs_count FROM companies WHERE ats='oracle_ce'").fetchone()
        self.assertEqual(row, ("ok", 1))
        cached = [r[0] for r in self.con.execute("SELECT url FROM site_pages WHERE source='oracle_ce' ORDER BY url")]
        self.assertEqual(cached, ["1", "2"])  # job 3 forgotten; job 1 kept as gone for its recheck

    def test_board_404_counts_toward_gone(self):
        r = {f"https://{HOST}/robots.txt": (404, None)}
        n, _ = self.run_board(r, "2026-12-04T12:00:00Z")
        self.assertIsNone(n)
        gone_first = self.con.execute("SELECT gone_first_at FROM companies WHERE ats='oracle_ce'").fetchone()[0]
        self.assertEqual(gone_first, "2026-12-04T12:00:00Z")

    def test_due_picks_board(self):
        due = crawl.due_boards(self.con, now="2026-12-04T12:00:00Z")
        self.assertIn(("oracle_ce", SLUG, "Acme Banco"), due)


if __name__ == "__main__":
    unittest.main()
