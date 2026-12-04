"""Company display names: Workday brand map, slug prettifier, crawl-time use and the backfill."""
import json
import os
import unittest

import db as dbm
import names
from display_names import WORKDAY_NAMES, clean_board, clean_legal, display_name, is_slugish, prettify
from sources import ashby, join, lever, workday
from sources.common import build_job

FX = os.path.join(os.path.dirname(__file__), "fixtures")
WD = "nvidia.wd5/NVIDIAExternalCareerSite"


class DisplayNameTest(unittest.TestCase):
    def test_prettify(self):
        self.assertEqual(prettify("acme-labs"), "Acme Labs")
        self.assertEqual(prettify("happy_brush"), "Happy Brush")
        self.assertEqual(prettify("3m"), "3M")
        self.assertEqual(prettify("p4b"), "P4B")
        self.assertEqual(prettify("cheapenergy24"), "Cheapenergy24")
        self.assertEqual(prettify("acme.jobs.personio.com"), "Acme")
        self.assertEqual(prettify("gm.wd5/Careers_GM"), "Gm")

    def test_slugish(self):
        self.assertTrue(is_slugish("binderholz", "binderholz"))
        self.assertTrue(is_slugish("paypal", "paypal.wd1/jobs"))
        self.assertTrue(is_slugish(None, "x"))
        self.assertTrue(is_slugish("acme labs", "acme-labs"))
        self.assertFalse(is_slugish("Binderholz", "binderholz"))
        self.assertFalse(is_slugish("Acme Corp", "acme"))

    def test_clean_legal(self):
        self.assertEqual(clean_legal("0020 PayPal, Inc."), "PayPal, Inc.")
        self.assertEqual(clean_legal("S73 Pfizer Investment Co., Ltd. China"), "Pfizer Investment Co., Ltd. China")
        self.assertEqual(clean_legal("ADUS-Adobe Inc."), "Adobe Inc.")
        self.assertEqual(clean_legal("Chile: Mastercard Chile Limitada"), "Mastercard Chile Limitada")
        self.assertEqual(clean_legal("3M Company"), "3M Company")
        self.assertEqual(clean_legal("Red Hat, LLC"), "Red Hat, LLC")

    def test_clean_board(self):
        self.assertEqual(clean_board("HackerRank Careers"), "HackerRank")
        self.assertEqual(clean_board("Acme - Jobs"), "Acme")
        self.assertEqual(clean_board("Acme | Career Site"), "Acme")
        self.assertEqual(clean_board("Steve Jobs"), "Steve Jobs")
        self.assertEqual(clean_board("Careers"), "Careers")
        self.assertEqual(display_name("greenhouse", "aon3d", "AON3D Careers"), "AON3D")

    def test_hosted_page_names(self):
        page = ('<html><title>OpenAI Jobs</title><script>{"organization":{"organizationId":"0c0a",'
                '"name":"OpenAI","publicWebsite":"https://openai.com/"}}</script>')
        self.assertEqual(ashby.org_name(page), "OpenAI")
        self.assertEqual(ashby.org_name("<title>Acme &amp; Co Jobs</title>"), "Acme & Co")
        self.assertIsNone(ashby.org_name("<html></html>"))
        self.assertEqual(lever.org_name("<head><title>Binance</title></head>"), "Binance")
        self.assertIsNone(lever.org_name("<title></title>"))

    def test_probe_returns_board_name(self):
        class C:
            def get_json(self, url):
                return 200, {"jobs": []}

            def get_text(self, url):
                assert url == "https://jobs.ashbyhq.com/openai", url
                return 200, '<title>OpenAI Jobs</title>'
        self.assertEqual(ashby.probe("openai", C()), (200, "OpenAI"))

    def test_workday_brand_beats_legal_entity_and_tenant(self):
        self.assertEqual(display_name("workday", "paypal.wd1/jobs", "0020 PayPal, Inc."), "PayPal")
        self.assertEqual(display_name("workday", "3m.wd1/Search", None), "3M")
        self.assertEqual(display_name("workday", "redhat.wd5/jobs", "redhat"), "Red Hat")
        # unknown tenant: legal entity without its code, else the tenant made readable
        self.assertEqual(display_name("workday", "acme.wd1/Ext", "0010 Acme Widgets, Inc."), "Acme Widgets, Inc.")
        self.assertEqual(display_name("workday", "acme-co.wd1/Ext", None), "Acme Co")

    def test_other_sources(self):
        self.assertEqual(display_name("join", "binderholz", "binderholz"), "Binderholz")
        self.assertEqual(display_name("join", "binderholz", "binderholz GmbH"), "binderholz GmbH")
        self.assertEqual(display_name("ashby", "eightsleep", None), "Eightsleep")
        self.assertEqual(display_name("ashby", "eightsleep", "Eight Sleep"), "Eight Sleep")
        self.assertEqual(display_name("lever", "acme-labs", ""), "Acme Labs")

    def test_map_has_no_em_dash_and_no_blank(self):
        for k, v in WORKDAY_NAMES.items():
            self.assertTrue(v.strip())
            self.assertNotIn("—", v)
            self.assertEqual(k, k.lower())


class CrawlTimeTest(unittest.TestCase):
    def test_build_job_never_stores_slug(self):
        j = build_job("join", "happybrush", "1", title="Data Engineer", locations=["Berlin, Germany"])
        self.assertEqual(j["company_name"], "Happybrush")
        self.assertTrue(j["dedupe_key"].startswith("happybrush|data engineer|"))

    def test_workday_normalize_uses_brand(self):
        with open(os.path.join(FX, "workday_nvidia_list.json"), encoding="utf-8") as f:
            r = json.load(f)["jobPostings"][0]
        j = workday.normalize(dict(r), WD)
        self.assertEqual(j["company_name"], "NVIDIA")
        r = dict(r, _org="2100 NVIDIA USA")
        self.assertEqual(workday.normalize(r, WD)["company_name"], "NVIDIA")
        self.assertEqual(workday.normalize(dict(r), "paypal.wd1/jobs")["company_name"], "PayPal")

    def test_ashby_without_name_is_prettified(self):
        with open(os.path.join(FX, "ashby_openrouter.json"), encoding="utf-8") as f:
            r = json.load(f)["jobs"][0]
        self.assertEqual(ashby.normalize(r, "open-router")["company_name"], "Open Router")
        self.assertEqual(ashby.normalize(r, "openrouter", "OpenRouter")["company_name"], "OpenRouter")

    def test_join_page_name_kept(self):
        j = join.normalize({"id": 1, "idParam": "1-x", "title": "Koch", "_company": "Momox GmbH"}, "momox")
        self.assertEqual(j["company_name"], "Momox GmbH")


class BackfillTest(unittest.TestCase):
    def setUp(self):
        self.con = dbm.connect(":memory:")
        rows = [
            ("workday:paypal.wd1/jobs:1", "workday", "paypal.wd1/jobs", "paypal", "paypal|engineer|US"),
            ("workday:paypal.wd1/jobs:2", "workday", "paypal.wd1/jobs", "0020 PayPal, Inc.", "0020paypal|analyst|US"),
            ("workday:redhat.wd5/jobs:3", "workday", "redhat.wd5/jobs", "redhat", "redhat|engineer|unknown"),
            ("join:binderholz:4", "join", "binderholz", "binderholz", "binderholz|tischler|AT"),
            ("greenhouse:gusto:5", "greenhouse", "gusto", "Gusto, Inc.", "gusto|engineer|US"),
            ("jazzhr:carter:6", "jazzhr", "carter", "Carter Lumber", "carterlumber|driver|US"),
            ("ashby:openai:7", "ashby", "openai", "Openai", "openai|researcher|global"),
        ]
        for jid, src, slug, name, dk in rows:
            self.con.execute("INSERT INTO jobs (id, source, company_slug, company_name, title, dedupe_key, is_open) "
                             "VALUES (?,?,?,?,?,?,1)", (jid, src, slug, name, "t", dk))
        dbm.save_company(self.con, "greenhouse", "gusto", "found", 200, "gusto", "Gusto", "Gusto, Inc.")
        dbm.save_company(self.con, "ashby", "openai", "found", 200, None, None, "OpenAI")
        self.con.commit()

    def get(self, jid):
        return self.con.execute("SELECT company_name, dedupe_key FROM jobs WHERE id=?", (jid,)).fetchone()

    def test_backfill_and_idempotent(self):
        changes = names.run(self.con, log=lambda *a: None)
        self.assertEqual(len(changes), 6)
        self.assertEqual(self.get("ashby:openai:7"), ("OpenAI", "openai|researcher|global"))
        self.assertEqual(self.get("workday:paypal.wd1/jobs:1"), ("PayPal", "paypal|engineer|US"))
        self.assertEqual(self.get("workday:paypal.wd1/jobs:2"), ("PayPal", "paypal|analyst|US"))
        self.assertEqual(self.get("workday:redhat.wd5/jobs:3"), ("Red Hat", "redhat|engineer|unknown"))
        self.assertEqual(self.get("join:binderholz:4"), ("Binderholz", "binderholz|tischler|AT"))
        self.assertEqual(self.get("greenhouse:gusto:5"), ("Gusto", "gusto|engineer|US"))
        self.assertEqual(self.get("jazzhr:carter:6"), ("Carter Lumber", "carterlumber|driver|US"))
        self.assertEqual(names.run(self.con, log=lambda *a: None), [])

    def test_dry_run_writes_nothing(self):
        self.assertEqual(len(names.run(self.con, dry_run=True)), 6)
        self.assertEqual(self.get("join:binderholz:4")[0], "binderholz")

    def test_key_matches_a_recrawl(self):
        names.run(self.con, log=lambda *a: None)
        j = build_job("workday", "redhat.wd5/jobs", "3", title="t", locations=[])
        self.assertEqual(j["dedupe_key"].split("|")[0], self.get("workday:redhat.wd5/jobs:3")[1].split("|")[0])


if __name__ == "__main__":
    unittest.main()
