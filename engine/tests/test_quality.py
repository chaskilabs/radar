import datetime as dt
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import quality as Q  # noqa: E402
import trust_rules as R  # noqa: E402


def codes(title, desc, url=None, apply_url=None, slug="acme", company="Acme"):
    return {r["code"] for r in Q.scam_signals(title, desc, url, apply_url, slug, company)}


TODAY = dt.date(2026, 12, 3).toordinal()


class TestLang(unittest.TestCase):
    CASES = [
        ("Senior Software Engineer", "We are looking for an engineer who will join our team and work with "
         "the product group. You have experience with Python and you are able to work across teams.", "en"),
        ("Desarrollador Backend", "Somos una empresa de tecnología y buscamos un desarrollador con experiencia "
         "en Python para nuestro equipo. Trabajarás con los clientes y el equipo de producto.", "es"),
        ("Desenvolvedor Backend", "Somos uma empresa de tecnologia e buscamos uma pessoa desenvolvedora com "
         "experiência em Python para a nossa equipe. Você vai trabalhar com os clientes.", "pt"),
        ("Backend Entwickler (m/w/d)", "Wir suchen dich als Entwickler für unser Team. Du hast Erfahrung mit "
         "Python und bist auf der Suche nach einer neuen Herausforderung bei uns.", "de"),
        ("Développeur Backend H/F", "Nous recherchons un développeur pour notre équipe. Vous avez une expérience "
         "avec Python et vous êtes motivé par les projets de nos clients.", "fr"),
        ("Sviluppatore Backend", "Siamo un'azienda tecnologica e ricerchiamo uno sviluppatore con esperienza "
         "in Python per il nostro team. Lavorerai con i clienti della nostra azienda.", "it"),
        ("Backend Ontwikkelaar", "Wij zoeken een ontwikkelaar voor ons team. Jij hebt ervaring met Python en "
         "je bent op zoek naar een nieuwe uitdaging bij een bedrijf dat groeit.", "nl"),
        ("Programista Backend", "Szukamy osoby do naszego zespołu. Oferujemy pracę w firmie, która jest "
         "liderem rynku, oraz rozwój dla osób z doświadczenie w Python.", "pl"),
        ("Backendutvecklare", "Vi söker en utvecklare till vårt team. Du har erfarenhet av Python och det är "
         "viktigt att du vill arbeta med våra kunder och kollegor.", "sv"),
    ]

    def test_languages(self):
        for title, desc, want in self.CASES:
            with self.subTest(want=want):
                self.assertEqual(Q.detect_lang(title, desc), want)

    def test_title_only_is_undetermined(self):
        self.assertEqual(Q.detect_lang("Senior FPGA Prototyping Engineer", ""), "und")
        self.assertEqual(Q.detect_lang("", None), "und")

    def test_german_gender_marker_in_title(self):
        self.assertEqual(Q.detect_lang("Berater (m/w/d) / Inhouse Consultant (m/w/d) SAP EWM", ""), "de")

    def test_unsupported_neighbours_are_und(self):
        no = ("Er du vår nye medarbeider?", "Vi søker deg som vil være med og ikke er redd for å jobbe. "
              "Du blir en del av et team hos oss med erfaring fra bransjen.")
        cs = ("Senior QA Specialist", "Náš tým hledá kolegu, který bude pracovat na kvalitě. Jako specialista "
              "budeš expertem a nabízíme práce v týmu, které jsme vybudovali.")
        self.assertEqual(Q.detect_lang(*no), "und")
        self.assertEqual(Q.detect_lang(*cs), "und")

    def test_mixed_short_text_is_und(self):
        self.assertEqual(Q.detect_lang("Engineer", "Python AWS Docker Kubernetes"), "und")


class TestScamTrue(unittest.TestCase):
    def test_fee_to_apply_en(self):
        self.assertIn("fee_to_apply", codes("Data entry", "To start, you must pay a registration fee of $50 "
                                            "before the training begins."))
        self.assertIn("fee_to_apply", codes("Clerk", "Applicants need to pay the application fee via the link."))

    def test_fee_to_apply_es_pt(self):
        self.assertIn("fee_to_apply", codes("Asesor", "Para comenzar debes pagar la inscripción de 30 soles."))
        self.assertIn("fee_to_apply", codes("Asesor", "Se cobra un pago de inscripción único al ingresar."))
        self.assertIn("fee_to_apply", codes("Vendedor", "É necessário pagar a taxa de inscrição para participar."))

    def test_starter_kit(self):
        self.assertIn("starter_kit", codes("Vendedora", "Solo tienes que comprar tu kit de inicio y empezar a vender."))
        self.assertIn("starter_kit", codes("Rep", "You will purchase a starter kit for $99 to begin."))

    def test_offplatform_contact_en_es_pt(self):
        self.assertIn("offplatform_contact", codes("Assistant", "Interested? Send your CV via WhatsApp to the recruiter."))
        self.assertIn("offplatform_contact", codes("Asistente", "Interesados envíanos tu CV por WhatsApp al +51 999 888 777"))
        self.assertIn("offplatform_contact", codes("Assistente", "Interessados chama no WhatsApp para a vaga."))
        self.assertIn("offplatform_contact", codes("Assistant", "Contact the hiring manager on Telegram: @hr_jobs_now"))
        self.assertIn("offplatform_contact", codes("Assistant", "Apply here: https://t.me/jobsnow"))

    def test_crypto_and_giftcards(self):
        self.assertIn("crypto_payment", codes("Task worker", "You deposit USDT first to unlock your daily tasks "
                                              "and commission."))
        self.assertIn("giftcard_payment", codes("Assistant", "You will buy Google Play gift cards and send the codes."))

    def test_check_cashing_and_reshipping(self):
        self.assertIn("check_cashing", codes("Assistant", "Deposit the check in your account and wire the "
                                             "remaining balance to our vendor."))
        self.assertIn("reshipping", codes("Logistics coordinator", "You will receive packages at your home and "
                                          "re-ship them to our clients abroad."))
        self.assertIn("reshipping", codes("Coordinador", "Deberás recibir paquetes en tu casa y reenviarlos."))

    def test_mlm_needs_two_phrases(self):
        self.assertIn("mlm_pattern", codes("Socio", "¡Sé tu propio jefe! Ingresos ilimitados desde el primer mes."))
        self.assertIn("mlm_pattern", codes("Partner", "Be your own boss with unlimited income."))

    def test_personal_email(self):
        self.assertIn("personal_email_contact", codes("Asistente", "Envía tu CV a reclutamiento.acme@gmail.com"))

    def test_offplatform_apply_link_host(self):
        self.assertIn("offplatform_apply_link", codes("x", "", url="https://wa.me/51999888777"))

    def test_hidden_needs_two_strong_signals(self):
        r = Q.scam_signals("Asistente", "Debes pagar la inscripción de 50 dólares. Interesados envíanos tu CV "
                           "por WhatsApp al +51 999 888 777", None, None, "acme", "Acme")
        score, hidden = Q.scam_verdict(r)
        self.assertGreaterEqual(score, R.HIDE_SCORE)
        self.assertEqual(hidden, 1)

    def test_blocklisted_domain_hides(self):
        R.BLOCKLIST_PORTALS["scam-portal.test"] = ("pay_to_apply", "test entry")
        try:
            r = Q.scam_signals("x", "", "https://jobs.scam-portal.test/123", None, "acme", "Acme")
            self.assertEqual({x["code"] for x in r} & {"blocklisted_domain"}, {"blocklisted_domain"})
            self.assertEqual(Q.scam_verdict(r)[1], 1)
        finally:
            del R.BLOCKLIST_PORTALS["scam-portal.test"]


class TestScamFalsePositives(unittest.TestCase):
    def test_whatsapp_api_product(self):
        self.assertEqual(codes("Backend Engineer", "You will build our integración con WhatsApp API and send "
                               "messages to customers via WhatsApp Business."), set())
        self.assertEqual(codes("Ingeniero", "Desarrollarás la integración con WhatsApp API para que las empresas "
                               "envíen mensajes a sus clientes por WhatsApp."), set())
        self.assertEqual(codes("PM", "We help businesses message customers via WhatsApp and Telegram channels."),
                         set())

    def test_crypto_industry(self):
        self.assertEqual(codes("Ops Analyst", "Join a leading crypto exchange. You will monitor bitcoin and USDT "
                               "deposits and withdrawals for our users."), set())
        self.assertEqual(codes("Engineer", "We are a crypto company building payments on Ethereum."), set())

    def test_anti_scam_disclaimers(self):
        d = ("Beware of recruitment fraud. We will never ask you to pay an application fee, cash a check, "
             "or purchase equipment, and we never communicate through WhatsApp, Telegram or Signal.")
        self.assertEqual(codes("Engineer", d), set())
        self.assertEqual(codes("Ingeniero", "Nunca te pediremos pagar una cuota de inscripción ni contactarte "
                               "por WhatsApp."), set())

    def test_community_links_and_product_contact(self):
        self.assertEqual(codes("BD Director", "Website https://acme.tech | Twitter https://twitter.com/acme | "
                               "Telegram https://t.me/acmeofficial | Reddit"), set())
        self.assertEqual(codes("Operator", "Operators work from Slack, where their messages reach candidates on "
                               "WhatsApp, and guide each candidate through onboarding."), set())

    def test_folded_company_names_own_their_domain(self):
        self.assertTrue(Q.company_owns_host("playfly.com", "playflysports", "Playﬂy Sports"))
        self.assertTrue(Q.company_owns_host("jobb.borjessonsbil.se", "borjessons", "Börjessons"))
        self.assertTrue(Q.company_owns_host("careers.beaire.com", "aireancientbaths", "AIRE Ancient Baths"))

    def test_fraud_notice_listing_fake_addresses(self):
        d = ("Examples of fraudulent email addresses:\n- info.acme.careers@gmail.com\n- Any email address "
             "not ending in acme.com. Please apply via our careers site.")
        self.assertEqual(codes("VP of People", d), set())

    def test_payment_processing_fees_and_benefits(self):
        self.assertEqual(codes("PM Payments", "Own pricing for card processing fees charged to merchants."), set())
        self.assertEqual(codes("Engineer", "Benefits: we cover visa fees and the gym registration fee."), set())

    def test_single_mlm_phrase_is_not_flagged(self):
        self.assertEqual(codes("Physician", "Private practice model - be your own boss!"), set())

    def test_retail_gift_cards_and_reships(self):
        self.assertEqual(codes("Cashier", "Help customers buy gift cards and process returns."), set())
        self.assertEqual(codes("Support", "Process refunds and reships for damaged orders."), set())
        self.assertEqual(codes("Engineer", "Tremendous is the platform for businesses to send payouts - gift "
                               "cards and money - to anyone."), set())

    def test_recruiter_whatsapp_without_candidate_context_is_quiet(self):
        self.assertEqual(codes("Engineer", "Our app lets you chat with friends on WhatsApp."), set())

    def test_company_domains_are_not_offsite(self):
        self.assertTrue(Q.company_owns_host("stripe.com", "stripe", "Stripe"))
        self.assertTrue(Q.company_owns_host("careers.acme.co.uk", "acme-labs", "Acme Labs"))
        self.assertFalse(Q.company_owns_host("evil-jobs.com", "stripe", "Stripe"))
        self.assertEqual(codes("x", "", url="https://stripe.com/jobs/1", slug="stripe", company="Stripe"), set())
        self.assertEqual(codes("x", "", url="https://job-boards.greenhouse.io/acme/jobs/1"), set())
        self.assertEqual(codes("x", "", url="https://werkenbij.sdu.nl/v/1", slug="lefebvresdu",
                               company="Lefebvre Sdu"), set())
        self.assertEqual(codes("x", "", url="https://cclfg.cclgroup.com/j/1", slug="cclgroup",
                               company="Connor, Clark & Lunn Financial Group Ltd."), set())
        self.assertIn("offsite_domain", codes("x", "", url="https://random-jobs.example/1", slug="stripe",
                                              company="Stripe"))

    def test_offsite_alone_never_hides(self):
        r = Q.scam_signals("x", "", "https://random-jobs.example/1", None, "stripe", "Stripe")
        self.assertEqual(Q.scam_verdict(r)[1], 0)


class TestGhost(unittest.TestCase):
    def iso(self, days_ago):
        return dt.date.fromordinal(TODAY - days_ago).isoformat() + "T00:00:00Z"

    def gc(self, **kw):
        return {r["code"] for r in Q.ghost_signals(today=TODAY, **kw)}

    def test_fresh_job_is_clean(self):
        self.assertEqual(self.gc(title="Engineer", posted_at=self.iso(5), first_seen=self.iso(1)), set())

    def test_open_60_and_posted_90(self):
        self.assertEqual(self.gc(title="Engineer", posted_at=self.iso(70), first_seen=self.iso(1)), {"open_60d"})
        self.assertEqual(self.gc(title="Engineer", posted_at=self.iso(100), first_seen=self.iso(1)),
                         {"open_60d", "posted_90d"})
        # first_seen alone counts for "open", never for "posted"
        self.assertEqual(self.gc(title="Engineer", posted_at=None, first_seen=self.iso(65)), {"open_60d"})

    def test_unknown_precision_ignores_posted_at(self):
        self.assertEqual(self.gc(title="Engineer", posted_at=self.iso(300), first_seen=self.iso(2),
                                 posted_precision="unknown"), set())

    def test_reposted(self):
        days = [TODAY - 100, TODAY - 50, TODAY - 5]
        self.assertIn("reposted", self.gc(title="Engineer", posted_at=self.iso(5), first_seen=self.iso(1),
                                          repost_days=days))
        far = [TODAY - 400, TODAY - 300, TODAY - 5]
        self.assertNotIn("reposted", self.gc(title="Engineer", posted_at=self.iso(5), first_seen=self.iso(1),
                                             repost_days=far))

    def test_evergreen(self):
        self.assertIn("evergreen_pool", self.gc(title="Talent Pool - Engineering", posted_at=self.iso(3),
                                                first_seen=self.iso(1)))
        self.assertIn("evergreen_pool", self.gc(title="Initiativbewerbung (m/w/d)", posted_at=None,
                                                first_seen=self.iso(1)))

    def test_repost_index_ignores_same_day_headcount_and_other_locations(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE jobs (id TEXT, company_name TEXT, title TEXT, location_raw TEXT, posted_at TEXT, "
                    "first_seen TEXT, posted_precision TEXT)")
        rows = []
        for i, d in enumerate((100, 60, 10)):  # same title + location, three posting days
            rows.append((f"a{i}", "Acme", "Sales Associate", "Lima, PE", self.iso(d), self.iso(1), "exact"))
        for i in range(5):  # five openings on the same day: headcount, not reposts
            rows.append((f"b{i}", "Acme", "Cashier", "Lima, PE", self.iso(3), self.iso(1), "exact"))
        for i, loc in enumerate(("Store 1", "Store 2", "Store 3")):  # chain stores
            rows.append((f"c{i}", "Acme", "Stocker", loc, self.iso(10 * i), self.iso(1), "exact"))
        con.executemany("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)", rows)
        idx = Q.build_repost_index(con)
        self.assertIn(Q.repost_key("Acme", "Sales Associate", "Lima, PE"), idx)
        self.assertNotIn(Q.repost_key("Acme", "Cashier", "Lima, PE"), idx)
        self.assertEqual([k for k in idx if "stocker" in k], [])


class TestRun(unittest.TestCase):
    def make_db(self):
        con = sqlite3.connect(":memory:")
        con.executescript("""
        CREATE TABLE jobs (id TEXT PRIMARY KEY, source TEXT, company_slug TEXT, company_name TEXT, title TEXT,
          description_text TEXT, url TEXT, apply_url TEXT, posted_at TEXT, first_seen TEXT, last_seen TEXT,
          posted_precision TEXT, location_raw TEXT, is_open INTEGER);
        CREATE TABLE companies (ats TEXT, slug TEXT, website TEXT);
        """)
        now = "2026-12-03T10:00:00Z"
        con.executemany("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            ("g:acme:1", "greenhouse", "acme", "Acme", "Engineer", "We are looking for an engineer who will join "
             "our team and work with the product group.", "https://job-boards.greenhouse.io/acme/jobs/1", None,
             "2026-08-01T00:00:00Z", now, now, "exact", "Remote", 1),
            ("g:acme:2", "greenhouse", "acme", "Acme", "Asistente", "Debes pagar la inscripción de 50 dólares. "
             "Interesados envíanos tu CV por WhatsApp al +51 999 888 777", "https://job-boards.greenhouse.io/x",
             None, "2026-12-01T00:00:00Z", now, now, "exact", "Lima", 1),
            ("g:acme:3", "greenhouse", "acme", "Acme", "Closed", "", None, None, None, now, now, "unknown", "", 0),
        ])
        return con

    def test_run_all_then_incremental(self):
        con = self.make_db()
        con.executescript(Q.SCHEMA)
        st = Q.run(con, "all", log=lambda *a: None, today=TODAY)
        self.assertEqual(st["text_checked"], 2)
        q = {r[0]: r[1:] for r in con.execute("SELECT job_id, lang, hidden, ghost, ghost_reasons FROM job_quality")}
        self.assertEqual(set(q), {"g:acme:1", "g:acme:2"})
        self.assertEqual(q["g:acme:1"][0], "en")
        self.assertEqual(q["g:acme:1"][1], 0)
        self.assertEqual(q["g:acme:1"][2], 1)
        self.assertIn("open_60d", q["g:acme:1"][3])
        self.assertEqual(q["g:acme:2"][1], 1)
        self.assertEqual(q["g:acme:2"][2], 0)
        reasons = json.loads(con.execute("SELECT scam_reasons FROM job_quality WHERE job_id='g:acme:2'").fetchone()[0])
        self.assertTrue(all(len(r["snippet"]) <= 150 for r in reasons))
        # nothing changed: an incremental run re-checks no text
        st2 = Q.run(con, "incremental", log=lambda *a: None, today=TODAY)
        self.assertEqual(st2["text_checked"], 0)
        # a changed description is picked up
        con.execute("UPDATE jobs SET description_text='Nuevo texto', last_seen='2099-01-01T00:00:00Z' "
                    "WHERE id='g:acme:2'")
        st3 = Q.run(con, "incremental", log=lambda *a: None, today=TODAY)
        self.assertEqual(st3["text_checked"], 1)
        self.assertEqual(con.execute("SELECT hidden FROM job_quality WHERE job_id='g:acme:2'").fetchone()[0], 0)

    def test_cut_short_walk_resumes_and_ghost_waits(self):
        from unittest import mock
        con = self.make_db()
        con.executescript(Q.SCHEMA)
        Q.run(con, "all", log=lambda *a: None, today=TODAY)
        Q._meta(con, "last_run_started", "2026-01-01T00:00:00Z")  # every open job counts as seen since
        con.execute("UPDATE jobs SET description_text = description_text || ' v2'")
        clock = {"t": 1000.0}

        class FakeTime:
            @staticmethod
            def time():
                return clock["t"]
        with mock.patch.object(Q, "BATCH", 1), mock.patch.object(Q, "time", FakeTime):
            orig = Q._write

            def tick(c, fn):  # each batch write advances the clock past the deadline
                orig(c, fn)
                clock["t"] += 10
            with mock.patch.object(Q, "_write", tick):
                st = Q.run(con, "incremental", log=lambda *a: None, today=TODAY, deadline=1005.0)
            self.assertFalse(st["complete"])
            self.assertEqual(st["text_checked"], 1)
            self.assertFalse(st["ghost_ran"])  # ghost walked moments ago in the full run
            self.assertIsNotNone(Q._meta(con, "text_cursor"))
            st2 = Q.run(con, "incremental", log=lambda *a: None, today=TODAY, deadline=None)
        self.assertTrue(st2["complete"])
        self.assertEqual(st2["resumed_from"], "g:acme:1")
        self.assertEqual(st2["text_checked"], 1)  # only the job after the cursor
        self.assertIsNone(Q._meta(con, "text_cursor"))


if __name__ == "__main__":
    unittest.main()


def test_is_ghost_needs_strong_evidence():
    import quality as Q
    assert Q.is_ghost([{"code": "open_60d", "days": 75}]) == 0
    assert Q.is_ghost([{"code": "open_60d", "days": 95}]) == 1
    assert Q.is_ghost([{"code": "reposted", "times": 3}]) == 1
    assert Q.is_ghost([{"code": "evergreen_pool"}]) == 1
    assert Q.is_ghost([{"code": "posted_90d", "days": 120}]) == 1
    assert Q.is_ghost([]) == 0
