"""Normalizer tests on small saved fixtures (no network)."""
import json
import os
import sqlite3
import unittest

import db as dbm
from policy import apply_policy, SOURCE_POLICY
from sources import ashby, greenhouse, lever, workable
from textutil import parse_salary_text, html_to_text

FX = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return json.load(f)


class Normalizers(unittest.TestCase):
    def check_common(self, j, source):
        self.assertTrue(j["id"].startswith(source + ":"))
        self.assertIn(j["workplace"], ("remote", "hybrid", "onsite", "unknown"))
        self.assertIn(j["eligibility_scope"], ("global", "countries", "regions", "unknown"))
        self.assertLessEqual(len(j["description_text"] or ""), 20000)
        self.assertEqual(j["distribution"], "full")
        self.assertEqual(j["source_label"], SOURCE_POLICY[source]["label"])
        if j["salary_min"] is not None:
            self.assertIn(j["salary_period"], ("year", "month", "hour"))

    def test_ashby(self):
        jobs = [ashby.normalize(r, "openrouter", "OpenRouter") for r in load("ashby_openrouter.json")["jobs"]]
        j = jobs[0]
        self.check_common(j, "ashby")
        self.assertEqual(j["workplace"], "remote")
        self.assertEqual(j["eligibility_countries"], ["US"])
        self.assertEqual((j["salary_min"], j["salary_max"], j["salary_currency"], j["salary_period"]),
                         (280000, 300000, "USD", "year"))
        self.assertTrue(j["posted_at"].endswith("Z"))
        self.assertEqual(j["dedupe_key"], "openrouter|account executive|US")

    def test_ashby_ignores_isRemote(self):
        raw = dict(load("ashby_openrouter.json")["jobs"][1])
        raw.update({"isRemote": True, "workplaceType": "Hybrid", "location": "London, UK", "secondaryLocations": []})
        j = ashby.normalize(raw, "openrouter")
        self.assertEqual(j["workplace"], "hybrid")
        self.assertEqual(j["eligibility_countries"], ["GB"])

    def test_greenhouse(self):
        jobs = [greenhouse.normalize(r, "netlify") for r in load("greenhouse_netlify.json")["jobs"]]
        j = jobs[0]
        self.check_common(j, "greenhouse")
        self.assertEqual(j["company_name"], "Netlify")
        self.assertEqual(j["workplace"], "remote")
        self.assertEqual(j["location_raw"], "Remote")
        self.assertNotIn("&lt;", j["description_text"])
        self.assertNotIn("<p>", j["description_text"])
        self.assertTrue(j["needs_review"])  # bare "Remote", no restriction in the text

    def test_lever(self):
        raws = load("lever_binance.json")
        j = lever.normalize(raws[1], "binance", "Binance")
        self.check_common(j, "lever")
        self.assertEqual(j["workplace"], "onsite")
        self.assertEqual(j["eligibility_countries"], ["AE"])
        self.assertTrue(j["url"].startswith("https://jobs.lever.co/binance/"))
        raw = dict(raws[0])  # synthetic salaryRange in the documented Lever shape
        raw["salaryRange"] = {"currency": "USD", "interval": "per-month-salary", "min": 5000, "max": 7000}
        j = lever.normalize(raw, "binance")
        self.assertEqual((j["salary_min"], j["salary_period"]), (5000, "month"))

    def test_workable(self):
        lst = load("workable_huggingface_list.json")["results"]
        det = load("workable_huggingface_detail.json")
        raw = dict(lst[0])
        raw.update({k: det[k] for k in ("description", "requirements", "benefits")})
        j = workable.normalize(raw, "huggingface", "Hugging Face")
        self.check_common(j, "workable")
        self.assertEqual(j["workplace"], "remote")
        # "- EMEA Remote" in the title is not a region (titles never make one); France is only an
        # anchor (hidden location), so the row stays France + needs_review.
        self.assertEqual((j["eligibility_regions"], j["eligibility_countries"], j["needs_review"]),
                         ([], ["FR"], True))
        self.assertTrue(j["description_text"])
        j2 = workable.normalize(lst[1], "huggingface")
        self.assertEqual(j2["eligibility_countries"], ["US"])


class PolicyAndDb(unittest.TestCase):
    def test_link_only_strips_content(self):
        j = ashby.normalize(load("ashby_openrouter.json")["jobs"][0], "openrouter")
        j["source"] = "getonbrd"
        j["evidence"] = "x" * 500
        apply_policy(j)
        self.assertEqual(j["distribution"], "link_only")
        self.assertEqual(j["description_text"], "")
        self.assertIsNone(j["salary_min"])
        self.assertEqual(len(j["evidence"]), 200)
        self.assertEqual(j["source_label"], "Get on Board")

    def test_upsert_and_close(self):
        con = dbm.connect(":memory:")
        jobs = [ashby.normalize(r, "openrouter") for r in load("ashby_openrouter.json")["jobs"]]
        dbm.upsert_jobs(con, jobs, "2026-12-01T00:00:00Z")
        dbm.upsert_jobs(con, jobs[:1], "2026-12-02T00:00:00Z")
        closed = dbm.close_missing(con, "ashby", "openrouter", "2026-12-02T00:00:00Z")
        self.assertEqual(closed, 2)
        row = con.execute("SELECT first_seen, last_seen, is_open, eligibility_countries FROM jobs WHERE id=?",
                          (jobs[0]["id"],)).fetchone()
        self.assertEqual(row, ("2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z", 1, '["US"]'))


class Text(unittest.TestCase):
    def test_salary_text(self):
        self.assertEqual(parse_salary_text("The base salary range is $150,000 - $200,000 USD per year."),
                         (150000, 200000, "USD", "year"))
        self.assertEqual(parse_salary_text("Compensation: €4.000 - €5.000 per month"), (4000, 5000, "EUR", "month"))
        self.assertEqual(parse_salary_text("Pay: $40 - $55 per hour"), (40, 55, "USD", "hour"))
        self.assertEqual(parse_salary_text("Salary range $120k to $160k"), (120000, 160000, "USD", "year"))
        self.assertIsNone(parse_salary_text("We raised $5M - $10M from investors"))
        self.assertIsNone(parse_salary_text("Salary: $3,000 - $4,000"))  # period unknown -> not stored

    def test_html(self):
        self.assertEqual(html_to_text("&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;&lt;script&gt;x&lt;/script&gt;"), "Hi & bye")


class Charset(unittest.TestCase):
    """Workday titles shown as "Adversarial Fraud Testing � Global": UTF-8 must be read as UTF-8."""
    TITLE = "Adversarial Fraud Testing — Global Consumer Trust"

    def test_body_decoded_with_response_charset(self):
        from net import Body, decode_body, json_body
        raw = self.TITLE.encode("utf-8")
        for ct in ("text/html; charset=utf-8", "text/html", "text/html; charset=ISO-8859-1",
                   "text/html; charset=windows-1252", 'text/html; charset="UTF-8"', "text/html; charset=bogus"):
            b = Body(raw)
            b.content_type = ct
            self.assertEqual(decode_body(b), self.TITLE, ct)
        latin = Body("Bogotá".encode("latin-1"))
        latin.content_type = "text/html; charset=ISO-8859-1"
        self.assertEqual(decode_body(latin), "Bogotá")  # real latin-1 still works
        j = Body(json.dumps({"title": self.TITLE}, ensure_ascii=False).encode("utf-8"))
        j.content_type = "application/json; charset=ISO-8859-1"  # a wrong label never applies to JSON
        self.assertEqual(json_body(j)["title"], self.TITLE)

    def test_mojibake_repaired_in_build_job(self):
        from sources import workday
        from textutil import fix_mojibake
        bad = self.TITLE.encode("utf-8").decode("cp1252")
        self.assertEqual(fix_mojibake(bad), self.TITLE)
        self.assertEqual(fix_mojibake("BogotÃ¡"), "Bogotá")
        for ok in ("Zürich", "São Paulo", "Café", "plain"):
            self.assertEqual(fix_mojibake(ok), ok)
        raw = {"title": bad, "externalPath": "/job/x_R171775", "bulletFields": ["R171775"]}
        j = workday.normalize(raw, "adobe.wd5/external_experienced")
        self.assertEqual(j["title"], self.TITLE)
        self.assertEqual(j["eligibility_scope"], "unknown")  # "Global" in the title is not global
        self.assertTrue(j["needs_review"])


if __name__ == "__main__":
    unittest.main()


def test_workday_underscore_location_names_country():
    """goddardenterprisesltd.wd5/gcggroup lists "GCG_Colombia_Bogota": without detail, the country must
    still be readable from the listing."""
    from sources import workday
    j = workday.normalize({"title": "Cocinero", "locationsText": "GCG_Colombia_Bogota",
                           "externalPath": "/job/GCG_Colombia_Bogota/Cocinero_R1"}, "goddardenterprisesltd.wd5/gcggroup")
    assert j["eligibility_countries"] == ["CO"]
    assert j["location_raw"] == "GCG Colombia Bogota"
