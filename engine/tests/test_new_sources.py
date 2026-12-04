"""New sources (Workday, Personio, Teamtailor, Recruitee, JazzHR, JOIN, Dover), robots wildcards,
dedupe across sources, freshness and the boilerplate-global fix. Saved fixtures only, no network."""
import datetime as dt
import json
import os
import unittest

import db as dbm
from classify import classify, eligible_for
from net import Robots, FetchError
from policy import SOURCE_POLICY
from sources import workday, personio, teamtailor, recruitee, jazzhr, join, dover, jsonld, sitemap

FX = os.path.join(os.path.dirname(__file__), "fixtures")
WD = "nvidia.wd5/NVIDIAExternalCareerSite"


def raw(name, mode="r"):
    with open(os.path.join(FX, name), mode, encoding=None if "b" in mode else "utf-8") as f:
        return f.read()


class FakeClient:
    """Maps URL -> (status, body). Records every URL asked for."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def _get(self, url):
        self.calls.append(url)
        for key, val in self.routes.items():
            if url == key or (key.endswith("*") and url.startswith(key[:-1])):
                return val
        return 404, None

    def get_json(self, url):
        s, b = self._get(url)
        return s, (json.loads(b) if s == 200 else None)

    def post_json(self, url, payload):
        s, b = self._get(url + "#offset=%d" % payload["offset"])
        return s, (json.loads(b) if s == 200 else None)

    def get_text(self, url, accept=None):
        return self._get(url)

    def request(self, url, method="GET", data=None, headers=None):
        s, b = self._get(url)
        return s, (b.encode("utf-8") if isinstance(b, str) else b)


class Common(unittest.TestCase):
    def check(self, j, source):
        self.assertTrue(j["id"].startswith(source + ":"))
        self.assertEqual(j["source_label"], SOURCE_POLICY[source]["label"])
        self.assertEqual(j["distribution"], "full")
        self.assertIn(j["posted_precision"], ("exact", "approx", "unknown"))
        self.assertIn(j["workplace"], ("remote", "hybrid", "onsite", "unknown"))


class Workday(Common):
    def test_normalize_with_detail(self):
        lst = json.loads(raw("workday_nvidia_list.json"))
        det = json.loads(raw("workday_nvidia_detail.json"))
        r = dict(lst["jobPostings"][0])
        r["_detail"] = det["jobPostingInfo"]
        j = workday.normalize(r, WD)
        self.check(j, "workday")
        self.assertEqual(j["id"], "workday:%s:JR2030844" % WD)
        self.assertEqual(j["eligibility_countries"], ["US"])
        self.assertEqual(j["posted_at"], "2026-12-02T00:00:00Z")
        self.assertEqual(j["posted_precision"], "approx")
        self.assertTrue(j["description_text"])
        self.assertTrue(j["url"].startswith("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/"))

    def test_list_only_relative_date_and_multi_location(self):
        r = json.loads(raw("workday_nvidia_list.json"))["jobPostings"][2]
        now = dt.datetime(2026, 12, 2, 12, tzinfo=dt.timezone.utc)
        j = workday.normalize(r, WD, now=now)
        self.assertEqual(j["posted_at"], "2026-11-29T00:00:00Z")  # "Posted 3 Days Ago"
        self.assertIsNone(j["location_raw"])  # "2 Locations" says nothing
        self.assertTrue(j["needs_review"])
        self.assertIsNone(workday.relative_date("Posted 30+ Days Ago", now))

    def test_leading_iso_code(self):
        for loc, cc in (("PH, Taguig", "PH"), ("DE, Kempten", "DE"), ("US, CA, Santa Clara", "US")):
            j = workday.normalize({"title": "X", "locationsText": loc, "externalPath": "/job/a_1",
                                   "bulletFields": ["1"]}, WD)
            self.assertEqual(j["eligibility_countries"], [cc], loc)

    def test_fetch_pages_and_details(self):
        lst = raw("workday_nvidia_list.json")
        base = "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite"
        c = FakeClient({base + "/jobs#offset=0": (200, lst), base + "/job/*": (200, raw("workday_nvidia_detail.json"))})
        out = workday.fetch(WD, c, details=1)
        self.assertEqual(len(out), 3)
        self.assertIn("_detail", out[0])
        self.assertNotIn("_detail", out[1])
        self.assertFalse(out.complete)  # total 2000 = Workday's cap: we cannot see everything


class Personio(Common):
    def test_feed(self):
        rows = personio.parse_feed(raw("personio_feed.xml", "rb"))
        self.assertEqual(len(rows), 3)
        j = personio.normalize(rows[1], "personio")
        self.check(j, "personio")
        self.assertEqual(j["eligibility_countries"], ["DE"])  # Munich | Berlin
        self.assertEqual((j["salary_min"], j["salary_currency"], j["salary_period"]), (110000.0, "EUR", "year"))
        self.assertEqual(j["url"], "https://personio.jobs.personio.de/job/2908467")
        j3 = personio.normalize(rows[2], "personio")
        self.assertEqual(j3["workplace"], "remote")
        # office Amsterdam vs "must be based in Germany, Austria or Switzerland": string kept, review
        self.assertEqual(j3["eligibility_countries"], ["NL"])
        self.assertTrue(j3["needs_review"])
        self.assertIn("Germany, Austria or Switzerland", j3["evidence"])

    def test_rejects_dtd(self):
        bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><workzag-jobs>&a;</workzag-jobs>'
        with self.assertRaises(Exception):
            personio.parse_feed(bomb)


class Teamtailor(Common):
    def test_rss(self):
        rows = teamtailor.parse_feed(raw("teamtailor_career.rss", "rb"))
        self.assertEqual(len(rows), 2)
        j = teamtailor.normalize(rows[0], "career")
        self.check(j, "teamtailor")
        self.assertEqual(j["id"], "teamtailor:career:8833785")
        self.assertEqual(j["workplace"], "hybrid")
        self.assertEqual(j["eligibility_countries"], ["US"])
        self.assertEqual(j["posted_at"], "2026-12-02T20:10:34Z")  # RFC 822 with +0100
        self.assertEqual(j["company_name"], "Teamtailor")
        self.assertEqual(SOURCE_POLICY["teamtailor"]["ai_train"], "no")


class Recruitee(Common):
    def test_offers(self):
        rows = json.loads(raw("recruitee_bunq.json"))["offers"]
        j = recruitee.normalize(rows[0], "bunq")
        self.check(j, "recruitee")
        self.assertEqual(j["workplace"], "hybrid")
        self.assertEqual(j["eligibility_countries"], ["FR"])
        self.assertEqual(j["posted_at"], "2026-11-27T15:40:24Z")  # "... UTC" suffix
        self.assertTrue(j["url"].startswith("https://careers.bunq.com/o/"))


class JazzHR(Common):
    def test_listing_and_jsonld(self):
        items = jazzhr.parse_listing(raw("jazzhr_listing.html"))
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["location"], "New York, NY")
        self.assertEqual(items[0]["company"], "Brennan Center for Justice")
        it = dict(items[0])
        it["_ld"] = jsonld.job_posting(raw("jazzhr_job.html"))
        j = jazzhr.normalize(it, "brennancenter")
        self.check(j, "jazzhr")
        self.assertEqual(j["eligibility_countries"], ["US"])
        self.assertEqual((j["salary_min"], j["salary_period"]), (18.4, "hour"))
        self.assertEqual(j["posted_precision"], "approx")  # datePosted is a day
        j2 = jazzhr.normalize(items[1], "brennancenter")  # listing only, no detail
        self.assertEqual(j2["posted_precision"], "unknown")
        self.assertEqual(j2["eligibility_countries"], ["US"])

    def test_resumator_template(self):
        items = jazzhr.parse_listing(raw("jazzhr_listing_resumator.html"))
        self.assertEqual(len(items), 2)
        self.assertEqual((items[0]["code"], items[0]["location"]), ("5sNzQ1DrJw", "Lebanon, NH"))
        self.assertEqual(jazzhr.normalize(items[0], "adimab")["eligibility_countries"], ["US"])

    def test_sitemap_companies(self):
        entries = list(sitemap.iter_file(os.path.join(FX, "jazzhr_sitemap.xml")))
        self.assertEqual(len(entries), 5)
        self.assertTrue(entries[0][0].endswith("?source=GS"))
        slugs = []
        for loc, _ in entries:
            m = jazzhr._HOST_RX.match(loc)
            if m and m.group(1) not in slugs:
                slugs.append(m.group(1))
        self.assertEqual(slugs, ["brennancenter", "hcc", "pchsak", "adimab"])

    def test_fetch(self):
        c = FakeClient({"https://brennancenter.applytojob.com/apply": (200, raw("jazzhr_listing.html")),
                        "https://brennancenter.applytojob.com/apply/*": (200, raw("jazzhr_job.html"))})
        out = jazzhr.fetch("brennancenter", c, details=2)
        self.assertEqual(sum(1 for x in out if "_ld" in x), 2)
        self.assertEqual(len(c.calls), 3)


class Join(Common):
    def test_company_and_job(self):
        pd = join.page_data(raw("join_company.html"))
        items = pd["jobs"]["items"]
        it = dict(items[0])
        it["_detail"] = join.page_data(raw("join_job.html"))["job"]
        j = join.normalize(it, "join", "JOIN")
        self.check(j, "join")
        self.assertEqual(j["workplace"], "hybrid")
        self.assertEqual(j["eligibility_countries"], ["ES"])
        self.assertEqual((j["salary_min"], j["salary_max"], j["salary_period"]), (90000.0, 105000.0, "year"))
        self.assertEqual(j["posted_precision"], "exact")
        self.assertNotIn("Ariadna", json.dumps(j))  # contact person never stored

    def test_fetch_and_sitemap(self):
        c = FakeClient({"https://join.com/companies/join": (200, raw("join_company.html")),
                        "https://join.com/companies/join/*": (200, raw("join_job.html"))})
        out = join.fetch("join", c, details=1)
        self.assertEqual(len(out), 2)
        self.assertIn("_detail", out[0])
        self.assertNotIn("contactName", out[0]["_detail"])
        locs = [l for l, _ in sitemap.iter_file(os.path.join(FX, "join_sitemap.xml"))]
        self.assertEqual(join._SLUG_RX.match(locs[0]).group(1), "bring")

    def test_next_data_template(self):
        pd = join.page_data(raw("join_company_next.html"))
        self.assertEqual(len(pd["jobs"]["items"]), 2)
        j = join.normalize(pd["jobs"]["items"][0], "lingoda", "Lingoda")
        self.assertTrue(j["title"])
        self.assertEqual(j["posted_precision"], "exact")

    def test_bad_page_raises(self):
        with self.assertRaises(FetchError):
            join.fetch("nope", FakeClient({}))


class Dover(unittest.TestCase):
    def test_census_only(self):
        entries = list(sitemap.iter_file(os.path.join(FX, "dover_jobs_sitemap.xml")))
        self.assertEqual(dover.census(entries=entries), {"sagemontessorischool": 1, "draftwise": 1, "bx": 2})
        self.assertFalse(dover.FETCHABLE)
        b = dover.fetch("bx")
        self.assertEqual(len(b), 0)
        self.assertFalse(b.complete)


class RobotsRules(unittest.TestCase):
    def test_wildcards(self):
        r = Robots("User-agent: *\nDisallow: /*/lp/\nDisallow: /api/\nAllow: /api/public$\n", "JobRadarResearch/0.1")
        self.assertTrue(r.allowed("/companies/join"))  # old parser read /*/lp/ as Disallow: /
        self.assertFalse(r.allowed("/companies/lp/x"))
        self.assertFalse(r.allowed("/api/v1"))
        self.assertTrue(r.allowed("/api/public"))
        self.assertFalse(r.allowed("/api/public/x"))

    def test_content_signal_and_named_agent(self):
        r = Robots("User-Agent: aihitdata\nDisallow: /\n\nUser-Agent: *\nDisallow: /app/\n"
                   "Content-Signal: search=yes, ai-train=no, ai-input=yes\n", "JobRadarResearch/0.1")
        self.assertTrue(r.allowed("/jobs.rss"))
        self.assertEqual(r.signals["ai-train"], "no")
        sr = Robots("User-agent: LinkedInBot\nAllow: /v1/companies/\n\nUser-agent: *\nDisallow: /\n", "JobRadarResearch/0.1")
        self.assertFalse(sr.allowed("/v1/companies/x/postings"))  # SmartRecruiters API stays off


class DedupeAndFreshness(unittest.TestCase):
    def job(self, source, slug, jid, url):
        return {"id": f"{source}:{slug}:{jid}", "source": source, "company_slug": slug, "company_name": "Acme",
                "title": "Data Engineer", "url": url, "canonical_url": url, "dedupe_key": "acme|data engineer|US",
                "posted_at": "2026-12-01T00:00:00Z", "posted_precision": "exact", "eligibility_countries": ["US"]}

    def test_two_sources_one_row(self):
        con = dbm.connect(":memory:")
        a = self.job("greenhouse", "acme", "1", "https://boards.greenhouse.io/acme/jobs/1")
        b = self.job("jazzhr", "acme", "X", "https://acme.applytojob.com/apply/X/Data-Engineer")
        dbm.upsert_jobs(con, [a], "2026-12-01T06:00:00Z")
        dbm.upsert_jobs(con, [b], "2026-12-01T09:00:00Z")
        self.assertEqual(con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        srcs = con.execute("SELECT source, url FROM job_sources WHERE job_id=? ORDER BY source", (a["id"],)).fetchall()
        self.assertEqual([s for s, _ in srcs], ["greenhouse", "jazzhr"])
        # greenhouse drops it, JazzHR still lists it: job stays open
        dbm.upsert_jobs(con, [b], "2026-12-02T00:00:00Z")
        dbm.close_missing(con, "greenhouse", "acme", "2026-12-02T00:00:00Z")
        self.assertEqual(con.execute("SELECT is_open FROM jobs").fetchone()[0], 1)
        dbm.close_missing(con, "jazzhr", "acme", "2026-12-03T00:00:00Z")
        self.assertEqual(con.execute("SELECT is_open FROM jobs").fetchone()[0], 0)

    def test_first_seen_never_moves_and_lag(self):
        con = dbm.connect(":memory:")
        a = self.job("greenhouse", "acme", "1", "u1")
        old = dict(a, id="greenhouse:acme:0", dedupe_key="acme|other|US", canonical_url="u0")
        dbm.upsert_jobs(con, [old], "2026-11-30T00:00:00Z")  # first crawl of the board
        dbm.upsert_jobs(con, [a], "2026-12-01T06:00:00Z")
        dbm.upsert_jobs(con, [a], "2026-12-02T06:00:00Z")
        row = con.execute("SELECT first_seen, last_seen, found_after_hours, new_since_first_crawl, n_sources "
                          "FROM jobs_v WHERE id=?", (a["id"],)).fetchone()
        self.assertEqual(row, ("2026-12-01T06:00:00Z", "2026-12-02T06:00:00Z", 6.0, 1, 1))
        hs = con.execute("SELECT hours_since_posted FROM jobs_v WHERE id=?", (a["id"],)).fetchone()[0]
        self.assertGreater(hs, 0)

    def test_same_source_not_merged(self):
        con = dbm.connect(":memory:")
        dbm.upsert_jobs(con, [self.job("greenhouse", "acme", "1", "u1"), self.job("greenhouse", "acme", "2", "u2")])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 2)


STRIPE = ("As a platform company powering businesses all over the world, Stripe processes payments online "
          "and in person. Anyone can start an internet business from anywhere in the world.")


class BoilerplateGlobal(unittest.TestCase):
    def test_company_boilerplate_is_not_global(self):
        for locs in (["N/A"], ["LOCATION"], []):
            r = classify(locations=locs, title="Engineering Manager, Commerce Systems", description=STRIPE)
            self.assertEqual(r["eligibility_scope"], "unknown", locs)
            self.assertTrue(r["needs_review"])
        r = classify(workplace="remote", locations=["Remote"], description="Our customers work from anywhere.")
        self.assertEqual(r["eligibility_scope"], "unknown")
        r = classify(workplace="remote", locations=["Remote"],
                     description="We help founders run a company from anywhere in the world.")
        self.assertEqual(r["eligibility_scope"], "unknown")

    def test_candidate_phrases_stay_global(self):
        for d in ("You can work from anywhere in the world.", "We hire anywhere.",
                  "This role is fully remote and open to candidates anywhere in the world."):
            r = classify(workplace="remote", locations=["Remote"], description=d)
            self.assertEqual(r["eligibility_scope"], "global", d)

    def test_placeholder_location_with_real_restriction(self):
        r = classify(locations=["N/A"], description="Candidates must reside in Canada.")
        self.assertEqual(r["eligibility_countries"], ["CA"])


class EligibleFor(unittest.TestCase):
    def test_review_rows_need_named_country(self):
        # needs_review rows: only a stored country or a stored LATAM/EU/NA region qualifies.
        amer = {"needs_review": 1, "evidence": "Remote, AMER", "eligibility_scope": "regions",
                "eligibility_regions": '["AMER"]', "eligibility_countries": "[]"}
        self.assertFalse(eligible_for(amer, "BR"))
        self.assertFalse(eligible_for(amer, "US"))
        self.assertFalse(eligible_for(amer, "PE"))
        named = dict(amer, eligibility_scope="countries", eligibility_countries='["AR", "BR", "MX"]',
                     eligibility_regions="[]")
        self.assertTrue(eligible_for(named, "BR"))
        self.assertFalse(eligible_for(named, "PE"))
        latam = dict(amer, eligibility_regions='["LATAM"]', evidence="Candidates must reside in Latin America.")
        self.assertTrue(eligible_for(latam, "PE"))
        emea = dict(amer, eligibility_regions='["EMEA"]', evidence="EMEA")
        self.assertFalse(eligible_for(emea, "DE"))
        unknown = {"needs_review": 1, "evidence": None, "eligibility_scope": "unknown"}
        self.assertFalse(eligible_for(unknown, "PE"))

    def test_title_evidence_never_qualifies(self):
        # A title word in `evidence` ("LATAM Controller") is not re-read as a place.
        row = {"needs_review": 1, "evidence": "Sr Manager, LATAM Controller", "eligibility_scope": "unknown",
               "eligibility_countries": "[]", "eligibility_regions": "[]"}
        self.assertFalse(eligible_for(row, "PE"))

    def test_amer_never_qualifies(self):
        row = {"needs_review": 0, "eligibility_scope": "regions", "eligibility_regions": ["AMER"]}
        for cc in ("PE", "US", "BR"):
            self.assertFalse(eligible_for(row, cc))

    def test_clean_rows(self):
        self.assertTrue(eligible_for({"needs_review": 0, "eligibility_scope": "global"}, "PE"))
        row = {"needs_review": 0, "eligibility_scope": "regions", "eligibility_regions": ["LATAM"]}
        self.assertTrue(eligible_for(row, "PE"))
        self.assertFalse(eligible_for(row, "US"))
        emea = {"needs_review": 0, "eligibility_scope": "regions", "eligibility_regions": ["EMEA"]}
        self.assertTrue(eligible_for(emea, "DE"))
        self.assertFalse(eligible_for(emea, "PE"))


if __name__ == "__main__":
    unittest.main()
