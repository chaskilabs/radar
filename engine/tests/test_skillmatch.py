import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db as dbm  # noqa: E402
import skillmatch as S  # noqa: E402
import skills_pass  # noqa: E402

TAX = S.load()
HERE = os.path.dirname(os.path.abspath(__file__))


def skills(text, title=""):
    return set(S.extract(title, text, TAX)["skills"])


class TestTextPrimitives(unittest.TestCase):
    def test_fold(self):
        self.assertEqual(S.fold("Aprendizaje Automático"), "aprendizaje automatico")
        self.assertEqual(S.fold("Führerschein"), "fuhrerschein")
        self.assertEqual(S.fold("fließend"), "fliessend")
        self.assertEqual(S.fold("Księgowość"), "ksiegowosc")

    def test_tokens_keep_tech_names(self):
        toks = [t[0] for t in S.tokenize("C++, C#, .NET, Node.js, R&D, P&L, ASP.NET, CI/CD, front-end, 3+")]
        self.assertEqual(toks, ["c++", "c#", ".net", "node.js", "r&d", "p&l", "asp.net", "ci", "cd", "front", "end", "3+"])

    def test_elision(self):
        self.assertEqual([t[0] for t in S.tokenize("l'anglais d'Excel")], ["anglais", "excel"])

    def test_breaks(self):
        toks = S.tokenize("product, design\nnext")
        self.assertEqual([t[4] for t in toks], [0, 1, 2])

    def test_parse_term(self):
        ph, rule = S.parse_term("=Go{ctx:tech;vn:to}")
        self.assertEqual(ph, "go")
        self.assertEqual(rule, {"cs": ["Go"], "ctx": "tech", "vn": ["to"]})
        self.assertEqual(S.parse_term("React.js"), ("react.js", None))
        self.assertEqual(S.split_terms("a;b{ctx:x;vn:y};c"), ["a", "b{ctx:x;vn:y}", "c"])


class TestAliases(unittest.TestCase):
    CASES = [
        ("Experience with JS and ECMAScript", "javascript"),
        ("Strong Javascript skills", "javascript"),
        ("React.js or ReactJS", "react"),
        ("We use Postgres", "postgresql"),
        ("Deploy on k8s", "kubernetes"),
        ("Google Cloud Platform", "gcp"),
        ("GCP, AWS and Azure cloud", "gcp"),
        ("MS Excel", "excel"),
        ("Backend in Node with Python", "nodejs"),
        ("TS and React frontend", "typescript"),
        ("ML models in production with Python", "machine_learning"),
        ("experiencia en aprendizaje automático", "machine_learning"),
        ("Golang microservices", "go"),
        ("PostgreSQL y MySQL", "mysql"),
        ("manejo de Excel avanzado", "excel"),
        ("Inglés avanzado", "lang_en"),
        ("Verhandlungssichere Englischkenntnisse", "lang_en"),
        ("la connaissance de l'anglais est un atout", "lang_en"),
        ("Carteira de habilitação (CNH) categoria B", "driving_license"),
        ("Atención al cliente por teléfono", "customer_service"),
        ("Contabilidad general y NIIF", "ifrs"),
        ("Gestión de inventarios", "inventory"),
        ("SEO y SEM", "seo"),
        ("Figma, Sketch and prototyping tools for design", "sketch"),
    ]

    def test_aliases(self):
        for text, want in self.CASES:
            with self.subTest(text=text):
                self.assertIn(want, skills(text))


class TestAmbiguity(unittest.TestCase):
    def test_go_language_vs_verb(self):
        self.assertIn("go", skills("Backend services in Python, Go and PostgreSQL"))
        self.assertNotIn("go", skills("We go above and beyond for our customers."))
        self.assertNotIn("go", skills("Go to market with our sales team."))
        self.assertNotIn("go", skills("Ready to go? Apply now."))

    def test_r(self):
        self.assertIn("r_lang", skills("Statistical analysis in R or Python"))
        self.assertNotIn("r_lang", skills("Contact R. Smith for details"))
        self.assertNotIn("r_lang", skills("Our R&D team builds products"))

    def test_c(self):
        self.assertIn("c", skills("Embedded firmware in C and C++"))
        self.assertNotIn("c", skills("Report to the C-level executives"))
        self.assertNotIn("c", skills("Plan C is our fallback"))

    def test_swift(self):
        self.assertIn("swift", skills("iOS apps in Swift and SwiftUI"))
        self.assertNotIn("swift", skills("SWIFT payments and wire transfers"))
        self.assertNotIn("swift", skills("We value swift decisions"))

    def test_spring(self):
        self.assertIn("spring", skills("Java with Spring Boot"))
        self.assertIn("spring", skills("Java and Spring microservices"))
        self.assertNotIn("spring", skills("Spring 2027 internship for students"))

    def test_rust(self):
        self.assertIn("rust", skills("Systems programming in Rust and C++"))
        self.assertNotIn("rust", skills("Prevent rust on metal parts"))

    def test_excel_verb(self):
        self.assertIn("excel", skills("Proficiency in Microsoft Excel"))
        self.assertNotIn("excel", skills("You will excel in a fast-paced team"))
        self.assertNotIn("excel", skills("Excel at building relationships"))

    def test_java_vs_javascript(self):
        s = skills("JavaScript developer")
        self.assertIn("javascript", s)
        self.assertNotIn("java", s)
        self.assertIn("java", skills("Java and Kotlin backend"))

    def test_office_location(self):
        self.assertNotIn("ms_office", skills("Work from our office in Lima"))
        self.assertIn("ms_office", skills("Manejo de paquete Office"))

    def test_english_needs_context(self):
        self.assertNotIn("lang_en", skills("Read the English version of this page"))
        self.assertIn("lang_en", skills("Fluent English required"))

    def test_gcp_cloud_vs_clinical(self):
        self.assertIn("gcp", skills("Infrastructure on GCP and Kubernetes"))
        self.assertIn("clinical_research", skills("Knowledge of GCP for clinical trials and study protocols"))
        self.assertNotIn("gcp", skills("Knowledge of GCP for clinical trials and study protocols"))

    def test_tableau_french(self):
        self.assertNotIn("tableau", skills("Mettre à jour le tableau de bord mensuel"))
        self.assertIn("tableau", skills("Dashboards in Tableau"))

    def test_portuguese_sem(self):
        self.assertNotIn("sem", skills("Trabalho remoto sem custo para o candidato"))
        self.assertIn("sem", skills("Experiência com SEM e SEO"))


class TestStructure(unittest.TestCase):
    def test_multiword_longest_match(self):
        s = skills("Ruby on Rails and React Native")
        self.assertIn("rails", s)
        self.assertIn("react_native", s)
        self.assertNotIn("react", s)

    def test_phrase_does_not_cross_punctuation(self):
        self.assertNotIn("product_design", skills("Work with product, design and engineering"))

    def test_plural_fallback(self):
        self.assertIn("databases", skills("Experience with database designs"))
        self.assertIn("illustration", skills("Crear ilustraciones para campañas"))

    def test_team_and_company_guards(self):
        self.assertNotIn("product_management", skills("Our Product Management team decides"))
        self.assertNotIn("recruiting", skills("Our equipo de reclutamiento te contactará"))
        self.assertNotIn("recruiting", skills("Impact Recruiting Solutions is hiring"))

    def test_degree_guard(self):
        s = skills("Bachelor's degree in Data Science or Statistics. Experience with Python.")
        self.assertNotIn("data_science", s)
        self.assertIn("python", s)
        self.assertNotIn("operations_mgmt", skills("Supply Chain, Operations Management, or a related field"))

    def test_about_section_dropped(self):
        d = "About us\nWe are a leading AI company that uses Salesforce.\nRequirements\n- Python and SQL"
        s = skills(d)
        self.assertNotIn("salesforce", s)
        self.assertIn("python", s)

    def test_required_vs_nice(self):
        d = ("Requirements\n- 5+ years with Python\n- PostgreSQL\nNice to have\n- Kubernetes\n"
             "- Experience with Terraform is a plus")
        r = S.extract("Backend Engineer", d, TAX)
        self.assertIn("python", r["required"])
        self.assertIn("postgresql", r["required"])
        self.assertIn("kubernetes", r["nice"])
        self.assertIn("terraform", r["nice"])

    def test_spanish_sections(self):
        d = "Requisitos: Java, Spring Boot y SQL.\nDeseable: Docker."
        r = S.extract("Desarrollador Java", d, TAX)
        self.assertIn("sql", r["required"])
        self.assertIn("docker", r["nice"])


class TestParaphrases(unittest.TestCase):
    """Step 5b: precise verb + object patterns (curated_para.txt)."""

    def test_account_management(self):
        self.assertIn("account_management", skills("You will manage and grow our key accounts in LATAM."))
        self.assertIn("account_management", skills("Gerir a carteira dos principais clientes da região."))
        self.assertNotIn("account_management", skills("Gestionar las cuentas a pagar y coordinar los pagos."))

    def test_data_and_engineering(self):
        s = skills("Build dashboards for the sales team and write SQL queries.")
        self.assertTrue({"data_visualization", "sql"} <= s, s)
        self.assertIn("itil", skills("Participate in the on-call rotation for production services."))
        self.assertIn("frontend_dev", skills("Ship features in React and TypeScript."))
        self.assertIn("unit_testing", skills("Design and implement unit, integration, and API tests."))

    def test_never_crosses_a_sentence(self):
        self.assertIn("roadmapping", skills("Definir el roadmap del equipo de datos."))
        self.assertNotIn("roadmapping", skills("Definir prioridades. Roadmap trimestral compartido."))

    def test_technical_support_needs_support_context(self):
        self.assertNotIn("technical_support", skills("Troubleshoot data pipeline failures."))
        self.assertIn("technical_support", skills("Troubleshoot customer issues and resolve tickets in Zendesk."))
        self.assertIn("technical_support", skills("Experience in technical support for SaaS products."))

    def test_methodology_team_is_not_a_team_name(self):
        self.assertIn("scrum", skills("You work in a Scrum team."))
        self.assertNotIn("product_management", skills("Our Product Management team decides"))

    def test_stack_line_is_not_company_text(self):
        d = "The stack is mostly PHP (Laravel), backed by MySQL and Redis."
        self.assertTrue({"laravel", "mysql", "redis"} <= skills(d))


class TestItemMetadata(unittest.TestCase):
    """Step 5c: broad flags and implied parents are data for matching; extraction never adds them."""

    def setUp(self):
        self.by = {it["id"]: it for it in TAX.skill_items}

    def test_broad_and_implies(self):
        self.assertTrue(self.by["process_improvement"].get("broad"))
        self.assertTrue(self.by["business_development"].get("broad"))
        self.assertFalse(self.by["python"].get("broad"))
        self.assertIn("sql", self.by["postgresql"]["implies"])
        self.assertIn("javascript", self.by["react"]["implies"])
        self.assertIn("machine_learning", self.by["pytorch"]["implies"])
        for it in TAX.skill_items:
            for p in it.get("implies", []):
                self.assertIn(p, self.by, (it["id"], p))
                self.assertNotEqual(p, it["id"])

    def test_extraction_does_not_add_implied(self):
        self.assertNotIn("sql", skills("Experience with PostgreSQL."))

    def test_para_entries_valid(self):
        n = len(TAX.skill_items)
        for item, slots in TAX.para:
            self.assertLess(item, n)
            self.assertFalse(slots[0][0].startswith("~"))
            self.assertFalse(slots[-1][0].startswith("~"))


class TestSeniorityYears(unittest.TestCase):
    def sen(self, title, desc=""):
        return S.extract(title, desc, TAX)["seniority"]

    def test_titles(self):
        self.assertEqual(self.sen("Senior Backend Engineer"), "senior")
        self.assertEqual(self.sen("Sr. Data Analyst"), "senior")
        self.assertEqual(self.sen("Junior Accountant"), "junior")
        self.assertEqual(self.sen("Software Engineering Intern"), "intern")
        self.assertEqual(self.sen("Desarrollador Java Ssr"), "mid")
        self.assertEqual(self.sen("Analista de Dados Pleno"), "mid")
        self.assertEqual(self.sen("Staff Software Engineer"), "staff")
        self.assertEqual(self.sen("Head of Marketing"), "head")
        self.assertEqual(self.sen("Director of Engineering"), "director")
        self.assertEqual(self.sen("Pasante de Marketing"), "intern")
        self.assertEqual(self.sen("Werkstudent Vertrieb (m/w/d)"), "intern")
        self.assertEqual(self.sen("Lead Generation Specialist"), None)
        self.assertEqual(self.sen("Staff Accountant"), None)

    def test_seniority_from_years(self):
        r = S.extract("Data Analyst", "Requirements: 6+ years of experience in analytics.", TAX)
        self.assertEqual((r["seniority"], r["seniority_from"], r["years_min"]), ("senior", "years", 6))

    def test_years(self):
        y = lambda d: S.extract("Analyst", d, TAX)["years_min"]  # noqa: E731
        self.assertEqual(y("At least 3 years of experience with SQL"), 3)
        self.assertEqual(y("3-5 years of relevant experience"), 3)
        self.assertEqual(y("Mínimo 2 años de experiencia en ventas"), 2)
        self.assertEqual(y("Experiência de 4 anos em logística"), 4)
        self.assertEqual(y("mindestens 5 Jahre Berufserfahrung"), 5)
        self.assertEqual(y("Expérience minimum 5 à 8 ans en marketing"), 5)
        self.assertEqual(y("dos años de experiencia"), 2)
        self.assertIsNone(y("Founded 20 years ago, we are a leader"))
        self.assertIsNone(y("Applicants must be 21 years of age"))
        self.assertEqual(y("2+ years of experience, or 10 years of experience in lieu of a degree"), 2)


class TestTitles(unittest.TestCase):
    def test_titles(self):
        self.assertEqual(S.match_titles(TAX, "Senior Backend Engineer (Python)"), ["backend_developer"])
        self.assertIn("data_analyst", S.match_titles(TAX, "Analista de Datos Jr"))
        self.assertIn("nurse", S.match_titles(TAX, "Enfermera UCI"))
        self.assertIn("sdr", S.match_titles(TAX, "Sales Development Representative (SDR)"))
        self.assertIn("warehouse_worker", S.match_titles(TAX, "Lagermitarbeiter (m/w/d)"))
        self.assertEqual(S.match_titles(TAX, "MCP Server Developer")[:1], ["software_engineer"])


class TestTaxonomyFiles(unittest.TestCase):
    def test_no_em_dash_in_labels(self):
        for it in TAX.skill_items + TAX.title_items:
            self.assertNotIn("—", it["es"])
            self.assertNotIn("—", it["en"])

    def test_unique_ids_and_valid_entries(self):
        ids = [it["id"] for it in TAX.skill_items]
        self.assertEqual(len(ids), len(set(ids)))
        n = len(TAX.skill_items)
        for ph, entries in TAX.skills["terms"].items():
            for item, ri in entries:
                self.assertLess(item, n)
                self.assertLess(ri, len(TAX.skills["rules"]))

    def test_ctx_groups_exist(self):
        for rule in TAX.skills["rules"] + TAX.titles["rules"]:
            if rule.get("ctx"):
                self.assertIn(rule["ctx"], TAX.ctx)


class TestProfiles(unittest.TestCase):
    """The synthetic CVs (no real people) used by phase 2."""
    EXPECT = {
        "01_react_dev_lima_es.txt": ({"react", "typescript", "nextjs", "aws", "docker", "figma"}, "frontend_developer", "senior"),
        "02_data_analyst_bogota_es.txt": ({"sql", "python", "powerbi", "tableau", "excel", "airflow"}, "data_analyst", "mid"),
        "03_ux_designer_cdmx_es.txt": ({"figma", "user_research", "prototyping", "wireframing", "design_systems"}, "ux_designer", "senior"),
        "04_sdr_buenos_aires_es.txt": ({"salesforce", "cold_calling", "prospecting", "b2b_sales", "hubspot"}, "sdr", "mid"),
        "05_support_bilingual_santiago_en.txt": ({"customer_support", "helpdesk_tools", "jira", "knowledge_base"}, "customer_support", "mid"),
        "06_nurse_madrid_es.txt": ({"critical_care", "medication_admin", "vital_signs", "triage", "bls"}, "nurse", "senior"),
        "07_accountant_quito_es.txt": ({"accounting", "ifrs", "tax", "payroll", "general_ledger"}, "accountant", "senior"),
        "08_logistics_coordinator_sao_paulo_pt.txt": ({"warehouse", "inventory", "wms", "transport", "lean"}, "logistics_coordinator", "lead"),
    }

    def test_cv_profiles(self):
        for name, (want, title, level) in self.EXPECT.items():
            with self.subTest(cv=name):
                p = S.extract_profile(open(os.path.join(HERE, "skills_eval", "cvs", name), encoding="utf-8").read(), TAX)
                self.assertTrue(want <= set(p["skills"]), want - set(p["skills"]))
                self.assertIn(title, p["titles"])
                self.assertEqual(p["seniority"], level)
                self.assertIn("lang_en", p["languages"])


class TestPass(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.executescript(dbm.SCHEMA)
        jobs = [("a:1", "Senior Python Developer", "Requirements\n- 5+ years with Python and PostgreSQL\nNice to have\n- Docker"),
                ("a:2", "Enfermera", "Requisitos: experiencia en UCI y administración de medicamentos."),
                ("a:3", "Closed job", "Java")]
        for jid, t, d in jobs:
            self.con.execute("INSERT INTO jobs (id, source, company_slug, title, description_text, first_seen, last_seen, "
                             "is_open) VALUES (?,?,?,?,?,?,?,?)",
                             (jid, "ashby", "acme", t, d, "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z",
                              0 if jid == "a:3" else 1))
        self.con.commit()

    def test_full_then_incremental(self):
        st = skills_pass.run(self.con, log=lambda m: None)
        self.assertEqual(st["mode"], "all")
        self.assertEqual(st["checked"], 2)
        row = self.con.execute("SELECT skills, required, nice, titles, seniority, years_min FROM job_skills "
                               "WHERE job_id='a:1'").fetchone()
        self.assertIn("python", json.loads(row[0]))
        self.assertIn("postgresql", json.loads(row[1]))
        self.assertEqual(json.loads(row[2]), ["docker"])
        self.assertEqual(json.loads(row[3]), ["backend_developer"])
        self.assertEqual((row[4], row[5]), ("senior", 5))
        self.assertIsNone(self.con.execute("SELECT 1 FROM job_skills WHERE job_id='a:3'").fetchone())
        # second run: nothing changed -> incremental, everything skipped by fingerprint
        self.con.execute("UPDATE jobs SET last_seen='2099-01-01T00:00:00Z'")
        st2 = skills_pass.run(self.con, log=lambda m: None)
        self.assertEqual(st2["mode"], "incremental")
        self.assertEqual(st2["checked"], 0)
        self.assertEqual(st2["skipped_unchanged"], 2)
        # a changed description is re-extracted
        self.con.execute("UPDATE jobs SET description_text='Requirements: Go and Kubernetes', "
                         "last_seen='2099-01-02T00:00:00Z' WHERE id='a:1'")
        st3 = skills_pass.run(self.con, log=lambda m: None)
        self.assertEqual(st3["checked"], 1)
        sk = json.loads(self.con.execute("SELECT skills FROM job_skills WHERE job_id='a:1'").fetchone()[0])
        self.assertIn("kubernetes", sk)
        self.assertNotIn("postgresql", sk)

    def test_deadline_does_not_move_cursor(self):
        st = skills_pass.run(self.con, deadline=0.0001, log=lambda m: None)
        self.assertFalse(st["complete"])
        self.assertIsNone(skills_pass._meta(self.con, "last_run_started"))

    def test_full_run_resumes_after_time_box(self):
        import time as _time
        old_batch, old_row = skills_pass.BATCH, skills_pass.row_for

        def slow_row(*a, **k):
            _time.sleep(0.2)
            return old_row(*a, **k)
        skills_pass.BATCH, skills_pass.row_for = 1, slow_row
        try:
            st = skills_pass.run(self.con, deadline=_time.time() + 0.1, log=lambda m: None)
        finally:
            skills_pass.BATCH, skills_pass.row_for = old_batch, old_row
        self.assertFalse(st["complete"])
        self.assertEqual(st["checked"], 1)
        st2 = skills_pass.run(self.con, log=lambda m: None)
        self.assertEqual(st2["resumed_from"], "a:1")
        self.assertEqual(st2["checked"], 1)
        self.assertTrue(st2["complete"])
        self.assertIsNone(skills_pass._meta(self.con, "all_cursor"))

    def test_incremental_run_resumes_after_time_box(self):
        import time as _time
        skills_pass.run(self.con, log=lambda m: None)
        self.con.execute("UPDATE jobs SET description_text = description_text || ' Docker', "
                         "last_seen='2099-01-01T00:00:00Z'")
        old_batch, old_row = skills_pass.BATCH, skills_pass.row_for

        def slow_row(*a, **k):
            _time.sleep(0.2)
            return old_row(*a, **k)
        skills_pass.BATCH, skills_pass.row_for = 1, slow_row
        try:
            st = skills_pass.run(self.con, deadline=_time.time() + 0.1, log=lambda m: None)
        finally:
            skills_pass.BATCH, skills_pass.row_for = old_batch, old_row
        self.assertEqual((st["mode"], st["complete"], st["checked"]), ("incremental", False, 1))
        first_since = st["since"]
        st2 = skills_pass.run(self.con, log=lambda m: None)
        self.assertEqual((st2["resumed_from"], st2["checked"], st2["complete"]), ("a:1", 1, True))
        self.assertIsNone(skills_pass._meta(self.con, "inc_cursor"))
        # the cycle start (from the cut-short run) becomes the next since, so nothing in between is lost
        self.assertGreaterEqual(skills_pass._meta(self.con, "last_run_started"), first_since)

    def test_taxonomy_change_forces_full_run(self):
        skills_pass.run(self.con, log=lambda m: None)
        skills_pass._write(self.con, lambda c: skills_pass._meta(c, "taxonomy_version", "old"))
        self.assertEqual(skills_pass.run(self.con, log=lambda m: None)["mode"], "all")

    def test_post_crawl_passes(self):
        import crawl
        out = crawl.run_post_passes(self.con, 1, log=lambda m: None)
        self.assertNotIn("error", out["quality"])
        self.assertNotIn("error", out["skills"])
        self.assertNotIn("error", out["area"])
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM job_area").fetchone()[0], 2)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM job_skills").fetchone()[0], 2)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM job_quality").fetchone()[0], 2)

    def test_prunes_deleted_jobs(self):
        skills_pass.run(self.con, log=lambda m: None)
        self.con.execute("DELETE FROM jobs WHERE id='a:2'")
        self.con.commit()
        self.con.execute("UPDATE jobs SET last_seen='2099-01-01T00:00:00Z'")
        st = skills_pass.run(self.con, log=lambda m: None)
        self.assertEqual(st["pruned"], 1)


if __name__ == "__main__":
    unittest.main()
