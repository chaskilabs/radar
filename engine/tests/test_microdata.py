"""schema.org JobPosting as microdata (SAP SuccessFactors Career Site Builder: mastalento.antamina.com,
jobs.cemex.com) read by sources/microdata.py and consumed by jsonld_site like JSON-LD. Synthetic fixtures
modeled on the CSB page structure; no network (RoutedClient: the real Client over a route table)."""
import os
import unittest
from unittest import mock

import crawl
import db as dbm
from sources import jsonld, jsonld_site, microdata
from tests.test_jsonld_site import RoutedClient

FX = os.path.join(os.path.dirname(__file__), "fixtures")
SITE = "https://talento.minera-andina.example"
SLUG = "talento.minera-andina.example"
PE = SITE + "/job/Supervisor%28a%29-Senior-de-Producci%C3%B3n-Mina/1338634662/"
MX = SITE + "/job/Monterrey-Gerente-de-Planta-&-Calidad-Nuev-64520/1461119033/"
GONE = SITE + "/job/Jefe-de-Almac'en-Lima/1400000001/"
NOW = "2026-12-04T12:00:00Z"
CSB_ROBOTS = ("User-agent: *\nDisallow: /applybutton/\nDisallow: /talentcommunity/\nDisallow: /mobile/talentcommunity/\n"
              "Disallow: /emailsubscribe/\nDisallow: /services/\nDisallow: /preapply/\nDisallow: /error\n")


def raw(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return f.read()


def routes(**over):
    r = {SITE + "/robots.txt": (200, CSB_ROBOTS), SITE + "/sitemap.xml": (200, raw("sf_sitemap.xml")),
         SITE + "/": (200, "<html><head><title>Empleos | Minera Andina</title></head><body></body></html>"),
         PE: (200, raw("sf_job_pe.html")), MX: (200, raw("sf_job_mx.html")),
         SITE + "/job/Jefe-de-Almac%27en-Lima/1400000001/": (404, None), GONE: (404, None),
         SITE + "/talentcommunity/apply/1338634662/": (200, raw("sf_job_pe.html"))}
    r.update(over)
    return r


class Reader(unittest.TestCase):
    def test_nested_items_meta_values_and_dates(self):
        items = microdata.items(raw("sf_job_pe.html"))
        self.assertEqual([i.get("@type") for i in items], ["JobPosting", "BreadcrumbList"])
        jp = items[0]
        self.assertEqual(jp["jobLocation"], {"@type": "Place", "address": {"@type": "PostalAddress",
                                                                            "streetAddress": "Peru"}})
        self.assertEqual(jp["datePosted"], "2026-11-28")  # Java Date at midnight: a day
        self.assertEqual(jp["validThrough"], "2027-01-09T05:00:00Z")
        self.assertEqual(jp["hiringOrganization"], "Minera Andina")
        self.assertEqual(jp["title"], "Supervisor(a) Senior de Producción Mina")
        # description keeps its inner HTML, unclosed <p>/<li> and void tags included, up to </span>
        self.assertTrue(jp["description"].startswith("<div><H2"))
        self.assertIn("Régimen 14x7.", jp["description"])
        self.assertNotIn("BreadcrumbList", jp["description"])

    def test_text_value_salary_and_employment(self):
        jp = microdata.items(raw("sf_job_mx.html"))[0]
        self.assertEqual(jp["title"], "Gerente de Planta & Calidad")  # tags stripped, entities decoded
        self.assertEqual(jp["employmentType"], "FULL_TIME")  # content attribute on a span
        self.assertEqual(jp["datePosted"], "2026-11-26T14:30:00Z")
        self.assertEqual(jp["baseSalary"]["value"]["minValue"], "45000")
        self.assertEqual(jsonld.salary(jp), (45000.0, 60000.0, "MXN", "month"))

    def test_value_attributes_and_repeats(self):
        page = ('<div itemscope itemtype="https://schema.org/JobPosting">'
                '<a itemprop="url" href="/job/1/">x</a><img itemprop="image" src="/l.png">'
                '<time itemprop="datePosted" datetime="2026-11-30">30 nov</time>'
                '<span itemprop="employmentType">FULL_TIME</span><span itemprop="employmentType">CONTRACTOR</span>'
                '<span itemprop="title name">Analista</span>'
                '<div itemprop="hiringOrganization" itemscope itemtype="http://schema.org/Organization">'
                '<span itemprop="name">Banco &amp; Co</span></div></div>')
        jp = microdata.items(page)[0]
        self.assertEqual((jp["url"], jp["image"], jp["datePosted"]), ("/job/1/", "/l.png", "2026-11-30"))
        self.assertEqual(jp["employmentType"], ["FULL_TIME", "CONTRACTOR"])
        self.assertEqual((jp["title"], jp["name"]), ("Analista", "Analista"))
        self.assertEqual(jp["hiringOrganization"], {"@type": "Organization", "name": "Banco & Co"})
        self.assertEqual(jsonld.organization_name(page), "Banco & Co")

    def test_no_microdata_and_broken_markup(self):
        self.assertEqual(microdata.items("<html><p>nothing</p></html>"), [])
        self.assertEqual(microdata.items(""), [])
        jp = microdata.items('<div itemscope itemtype="http://schema.org/JobPosting"><h1 itemprop="title">Jefe'
                             '</div></span><p itemprop="description"><b>Texto')[0]
        self.assertEqual(jp["title"], "Jefe")  # closed by its parent's end tag
        self.assertNotIn("description", jp)  # outside the item once the item div closed
        self.assertEqual(microdata.java_date("Sat Nov 28 00:00:00 UTC 2026"), "2026-11-28")
        self.assertEqual(microdata.java_date("2026-11-28"), "2026-11-28")
        self.assertEqual(microdata.java_date("Sat Feb 30 00:00:00 UTC 2026"), "Sat Feb 30 00:00:00 UTC 2026")

    def test_json_ld_wins_over_microdata(self):
        page = ('<script type="application/ld+json">{"@type":"JobPosting","title":"From LD"}</script>'
                + raw("sf_job_mx.html"))
        self.assertEqual([p["title"] for p in jsonld.postings(page)], ["From LD"])
        self.assertEqual([p["title"] for p in jsonld.postings(raw("sf_job_mx.html"))], ["Gerente de Planta & Calidad"])


class Normalize(unittest.TestCase):
    def test_peru_street_address_only(self):
        r = jsonld_site.raw_for_page(PE, raw("sf_job_pe.html"))
        j = jsonld_site.normalize(r, SLUG)
        self.assertEqual(j["title"], "Supervisor(a) Senior de Producción Mina")
        self.assertEqual(j["company_name"], "Minera Andina")
        self.assertEqual(j["location_raw"], "Peru")
        self.assertEqual(j["eligibility_countries"], ["PE"])
        self.assertEqual((j["posted_at"], j["posted_precision"]), ("2026-11-28T00:00:00Z", "approx"))
        self.assertEqual(j["apply_url"], SITE + "/talentcommunity/apply/1338634662/?locale=es_ES")  # linked, never fetched
        self.assertIn("Misión del puesto", j["description_text"])
        self.assertIn("Coordinar con Planeamiento Mina.", j["description_text"])
        self.assertNotIn("<", j["description_text"])

    def test_mexico_full_address_salary(self):
        j = jsonld_site.normalize(jsonld_site.raw_for_page(MX, raw("sf_job_mx.html")), SLUG)
        self.assertEqual(j["location_raw"], "Monterrey, Nuevo León, Mexico")
        self.assertEqual(j["eligibility_countries"], ["MX"])
        self.assertEqual(j["employment_type"], "Full-time")
        self.assertEqual((j["salary_min"], j["salary_max"], j["salary_currency"], j["salary_period"]),
                         (45000.0, 60000.0, "MXN", "month"))
        self.assertEqual(j["posted_precision"], "exact")
        self.assertIn("10 años de experiencia", j["description_text"])


class FetchCSB(unittest.TestCase):
    def add(self, con, pattern="^/job/"):
        slug, cfg = jsonld_site.make_config(SITE + "/", SITE + "/sitemap.xml", pattern)
        with con:
            dbm.save_company(con, "jsonld", slug, "found", 200, None, None, "Minera Andina")
            con.execute("UPDATE companies SET config=? WHERE ats='jsonld' AND slug=?", (__import__("json").dumps(cfg), slug))
        return slug

    def test_sitemap_pattern_and_robots(self):
        con = dbm.connect(":memory:")
        self.add(con)
        c = RoutedClient(routes())
        b = jsonld_site.fetch(SLUG, c, con=con, now=NOW)
        self.assertTrue(b.complete)
        self.assertEqual(sorted(r["url"] for r in b), sorted([MX, PE]))  # the 404 one is left out
        self.assertFalse([u for u in c.calls if "/talentcommunity/" in u or "/apply" in u])

    def test_without_pattern_robots_still_blocks_apply(self):
        con = dbm.connect(":memory:")
        self.add(con, pattern=None)
        c = RoutedClient(routes())
        b = jsonld_site.fetch(SLUG, c, con=con, now=NOW)
        self.assertEqual(sorted(r["url"] for r in b), sorted([MX, PE]))
        self.assertFalse([u for u in c.calls if "/talentcommunity/" in u])  # robots.txt: Disallow

    def test_crawl_board_end_to_end(self):
        con = dbm.connect(":memory:")
        self.add(con)
        with mock.patch.object(jsonld_site, "now_iso", return_value=NOW), \
                mock.patch.object(crawl, "now_iso", return_value=NOW):
            n = crawl.crawl_board(con, RoutedClient(routes()), "jsonld", SLUG, "Minera Andina", log=lambda m: None)
        self.assertEqual(n, 2)
        rows = dict(con.execute("SELECT title, eligibility_countries FROM jobs WHERE is_open=1").fetchall())
        self.assertEqual(set(rows), {"Supervisor(a) Senior de Producción Mina", "Gerente de Planta & Calidad"})


if __name__ == "__main__":
    unittest.main()


def test_caps_bound_work_on_hostile_pages():
    import time
    from sources import microdata as MD
    many = '<div itemscope itemtype="http://schema.org/JobPosting">' + '<span itemprop="skills">x</span>' * 20000 + "</div>"
    t0 = time.time()
    items = MD.items(many) if hasattr(MD, "items") else MD.parse(many)
    assert time.time() - t0 < 5
    big = ('<div itemscope itemtype="http://schema.org/JobPosting"><div itemprop="title">'
           + "a" * 2_000_000 + "</div></div>")
    t0 = time.time()
    MD.items(big) if hasattr(MD, "items") else MD.parse(big)
    assert time.time() - t0 < 5


def test_successfactors_city_and_iso2_street_address():
    """CSB writes streetAddress "Tumbes, PE": the ISO-2 code is the country, unless it could be a US state
    or Canadian province ("Denver, CO" stays as written)."""
    def locs(street, lang=None):
        return jsonld_site._job_locations({"jobLocation": {"@type": "Place", "address": {
            "@type": "PostalAddress", "streetAddress": street}}}, lang)
    assert locs("Tumbes, PE") == (["Tumbes, Peru"], ["PE"])
    assert locs("Aguascalientes, MX") == (["Aguascalientes, Mexico"], ["MX"])
    assert locs("Denver, CO") == (["Denver, CO"], [])          # could be Colorado: left to the classifier
    assert locs("Denver, CO", "en") == (["Denver, CO"], [])
    assert locs("Barranquilla, CO", "es") == (["Barranquilla, Colombia"], ["CO"])  # Spanish page: Colombia
    assert locs("Neuquen, AR", "es") == (["Neuquen, Argentina"], ["AR"])
    assert locs("Peru") == (["Peru"], [])
    assert locs("Callao, PE, 07001") == (["Callao, Peru"], ["PE"])        # postal code dropped
    assert locs("Monterrey, NLE, MX, 64400") == (["Monterrey, NLE, Mexico"], ["MX"])
    assert locs("NI") == (["Nicaragua"], ["NI"])                           # bare country code (empleos.grupoq.com)
    assert locs("CO") == (["CO"], [])
    assert locs("CO", "es") == (["Colombia"], ["CO"])
    page = ('<html lang="es-AR"><head></head><body><div itemscope itemtype="http://schema.org/JobPosting">'
            '<span itemprop="title">Analista</span><span itemprop="jobLocation" itemscope '
            'itemtype="http://schema.org/Place"><span itemprop="address" itemscope '
            'itemtype="http://schema.org/PostalAddress"><meta itemprop="streetAddress" content="CABA, AR">'
            '</span></span></div></body></html>')
    raw_ = jsonld_site.raw_for_page(SITE + "/job/x/9/", page)
    assert raw_["lang"] == "es"
    assert jsonld_site.normalize(raw_, SLUG)["eligibility_countries"] == ["AR"]
    j = jsonld_site.normalize({"id": "1", "url": SITE + "/job/x/1/", "ld": {
        "@type": "JobPosting", "title": "Asesor de Atención", "jobLocation": {"@type": "Place", "address": {
            "@type": "PostalAddress", "streetAddress": "Tumbes, PE"}}}}, SLUG)
    assert j["eligibility_countries"] == ["PE"]


def test_title_falls_back_to_og_title():
    """A CSB page without itemprop="title" (jobs.pan-american-energy.com) takes the og:title."""
    page = ('<html><head><meta property="og:title" content="Ingeniero/a de Seguridad de Procesos- Campana" />'
            '</head><body><div itemscope itemtype="http://schema.org/JobPosting">'
            '<span itemprop="jobLocation" itemscope itemtype="http://schema.org/Place"><span itemprop="address" '
            'itemscope itemtype="http://schema.org/PostalAddress"><meta itemprop="streetAddress" '
            'content="Buenos Aires, AR"></span></span></div></body></html>')
    r = jsonld_site.raw_for_page(SITE + "/job/x/1452959033/", page)
    assert r["ld"]["title"] == "Ingeniero/a de Seguridad de Procesos- Campana"
    page2 = page.replace('content="Ingeniero', 'content="Jefe\'s Ingeniero')
    assert jsonld_site.raw_for_page(SITE + "/job/x/1/", page2)["ld"]["title"].startswith("Jefe's")
    assert jsonld_site.raw_for_page(SITE + "/job/x/2/", page.replace(
        'itemtype="http://schema.org/JobPosting">', 'itemtype="http://schema.org/JobPosting"><span itemprop="title">Analista</span>'))["ld"]["title"] == "Analista"


def test_structured_address_short_region_and_country_name():
    """SuccessFactors truncates addressRegion to 4 letters; next to a country it is dropped so "DC" / "WA"
    are not read as US states, and a written-out country also gives its code as a hint."""
    def locs(city, region, country):
        return jsonld_site._job_locations({"jobLocation": {"@type": "Place", "address": {
            "@type": "PostalAddress", "addressLocality": city, "addressRegion": region, "addressCountry": country}}})
    assert locs("Bogotá", "DC", "Colombia") == (["Bogotá, Colombia"], ["CO"])
    assert locs("Perth", "WA", "Australia") == (["Perth, Australia"], ["AU"])
    assert locs("Grand Prairie", "TX", "United States") == (["Grand Prairie, United States"], ["US"])
    assert locs("Lima", "Lima", "PE") == (["Lima, Peru"], ["PE"])
    assert locs("Monterrey", "Nuevo León", "MX") == (["Monterrey, Nuevo León, Mexico"], ["MX"])
    j = jsonld_site.normalize({"id": "1", "url": SITE + "/job/x/1/", "ld": {
        "@type": "JobPosting", "title": "Supervisor", "jobLocation": {"@type": "Place", "address": {
            "@type": "PostalAddress", "addressLocality": "Bogotá", "addressRegion": "DC",
            "addressCountry": "Colombia"}}}}, SLUG)
    assert j["eligibility_countries"] == ["CO"]


def test_description_given_twice_is_joined():
    """careers.nemak.com repeats itemprop="description": the reader returns a list, the text joins it."""
    assert jsonld.description({"description": ["<p>Uno</p>", "<p>Dos</p>"]}).split() == ["Uno", "Dos"]
    assert jsonld.description({"description": None}) == ""
