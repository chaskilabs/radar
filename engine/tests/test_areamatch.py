"""Tests for engine/areamatch.py (area / specialty / level rules) and engine/area_pass.py.

Run from radar/:  python -m pytest -q engine/tests/test_areamatch.py
"""
import json
import os
import sqlite3
import sys
import tempfile
import shutil
import time as _time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import areamatch as A  # noqa: E402
import area_pass  # noqa: E402

AR = A.load()


def c(title, dept=None, skills=None):
    return A.classify(title, dept, skills, ar=AR)


class TestTaxonomy(unittest.TestCase):
    def test_shape(self):
        self.assertGreaterEqual(len(AR.area_ids), 15)
        for a in AR.data["areas"]:
            self.assertTrue(3 <= len(a["specs"]) <= 8, a["id"])
            for s in a["specs"]:
                self.assertTrue(s["id"].startswith(a["id"] + "."))
                self.assertRegex(s["id"], r"^[a-z_]+\.[a-z_]+$")
        self.assertEqual(AR.level_ids, ["practicas", "junior", "analista", "senior", "jefatura", "gerencia", "direccion"])

    def test_labels_have_no_em_dash(self):
        labels = list(AR.area_label.values()) + list(AR.spec_label.values()) + list(AR.level_label.values())
        self.assertFalse([x for x in labels if "—" in x])

    def test_related_is_symmetric_and_valid(self):
        valid = set(AR.area_ids) | set(AR.spec_ids)
        for k, vs in AR.related.items():
            self.assertIn(k, valid)
            for v in vs:
                self.assertIn(v, valid)
                self.assertIn(k, AR.related[v])
        self.assertIn("operaciones.compras", AR.related["operaciones.logistica"])

    def test_version_changes_with_data(self):
        with open(A.AREAS_FILE, encoding="utf-8") as fh:
            raw = json.load(fh)
        v1 = A.compile_data(raw)["version"]
        raw["terms"]["operaciones.logistica"].append("zzz nueva palabra")
        self.assertNotEqual(A.compile_data(raw)["version"], v1)

    def test_bad_target_rejected(self):
        with open(A.AREAS_FILE, encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["terms"]["nope.nada"] = ["x"]
        with self.assertRaises(ValueError):
            A.compile_data(raw)


class TestClassify(unittest.TestCase):
    def check(self, title, spec, level, dept=None):
        r = c(title, dept)
        self.assertEqual((r["spec"] or r["area"], r["level"]), (spec, level), title)

    def test_brief_examples(self):
        self.check("Jefe de Procesos y Mejora Continua", "operaciones.procesos", "jefatura")
        self.check("Continuous Improvement Manager", "operaciones.procesos", "jefatura")
        self.check("Gerente de Excelencia Operacional", "operaciones.procesos", "gerencia")
        self.check("Process Excellence Lead", "operaciones.procesos", "jefatura")
        self.check("Lean Six Sigma Black Belt", "operaciones.procesos", "senior")

    def test_logistics_synonyms(self):
        # one family of work under many names (recruiter input): all land in Operaciones
        for t, spec, lvl in (("Jefe de Almacén", "operaciones.logistica", "jefatura"),
                             ("Supply Chain Manager", "operaciones.logistica", "jefatura"),
                             ("Gerente de Abastecimiento", "operaciones.compras", "gerencia"),
                             ("Superintendente de Logística", "operaciones.logistica", "gerencia"),
                             ("Coordinador de Distribución", "operaciones.logistica", "jefatura"),
                             ("Analista de Compras", "operaciones.compras", "analista"),
                             ("Planner de demanda", "operaciones.logistica", "analista"),
                             ("Jefa de Inventarios", "operaciones.logistica", "jefatura"),
                             ("Analista de Comercio Exterior", "operaciones.logistica", "analista"),
                             ("Supervisora de Transporte", "operaciones.logistica", "jefatura")):
            self.check(t, spec, lvl)

    def test_levels(self):
        for t, lvl in (("Subgerente de Finanzas", "gerencia"), ("Superintendente de Mina", "gerencia"),
                       ("Supervisora de Ventas", "jefatura"), ("Coordinadora de Marketing", "jefatura"),
                       ("Asistente de Contabilidad", "junior"), ("Auxiliar Contable", "junior"),
                       ("Practicante de Recursos Humanos", "practicas"), ("Software Engineer Intern", "practicas"),
                       ("Senior Data Analyst", "senior"), ("Data Analyst", "analista"), ("VP of Engineering", "direccion"),
                       ("Chief Financial Officer", "direccion"), ("Head of Marketing", "gerencia"),
                       ("Senior Manager, FP&A", "gerencia"), ("General Manager", "gerencia"),
                       ("Director Comercial", "direccion"), ("Associate Director, Compliance", "gerencia"),
                       ("Tech Lead", "jefatura"), ("Staff Software Engineer", "senior"), ("Engineer II", "analista"),
                       ("Software Engineer III", "senior"), ("Analista Semi Senior", "analista")):
            self.assertEqual(c(t)["level"], lvl, t)

    def test_manager_ic_roles_are_not_jefatura(self):
        for t, lvl in (("Account Manager", "analista"), ("Product Manager", "analista"), ("Project Manager", "analista"),
                       ("Senior Product Manager", "senior"), ("Customer Success Manager", "analista"),
                       ("Gerente de Relacionamento Pleno", "analista"), ("Marketing Manager", "jefatura"),
                       ("Engineering Manager", "jefatura"), ("Group Product Manager", "jefatura")):
            self.assertEqual(c(t)["level"], lvl, t)

    def test_gendered_and_accents(self):
        self.assertEqual(c("Vendedor.a Campaña de Navidad", "Puestos Tienda")["area"], "comercial")
        self.assertEqual(c("Enfermera")["spec"], "salud.enfermeria")
        self.assertEqual(c("ENFERMERO/A")["spec"], "salud.enfermeria")
        self.assertEqual(c("Diseñadora Gráfica")["spec"], "diseno.grafico")
        self.assertEqual(c("Jefa de Contabilidad")["level"], "jefatura")

    def test_department_breaks_ties_never_overrides(self):
        self.assertEqual(c("Recruiter", "Engineering")["area"], "personas")
        r = c("Manager", "Finance")
        self.assertEqual((r["area"], r["src"]), ("finanzas", "dept"))
        self.assertIsNone(c("Manager")["area"])

    def test_veto_turns_off_fallbacks(self):
        self.assertIsNone(c("Banco de Talentos", "People")["area"])
        self.assertIsNone(c("Unsolicited application", "Finance")["area"])

    def test_skills_fallback(self):
        r = A.classify("Engineer", None, ["python", "django", "postgresql", "docker", "react"], ar=AR)
        self.assertEqual((r["area"], r["src"]), ("tecnologia", "skills"))
        self.assertIsNone(A.classify("Engineer", None, ["excel", "python"], ar=AR)["area"])

    def test_unknown_is_allowed(self):
        r = c("Join us in Mexico")
        self.assertEqual((r["area"], r["level"]), (None, None))

    def test_untrusted_text(self):
        for t in ("<script>alert(1)</script>", "constructor __proto__", "", None, "x" * 5000):
            c(t, t)


class TestProfile(unittest.TestCase):
    def test_cv_headline_and_neighbours(self):
        cv = ("María Pérez\nLima, Perú\nJefa de Logística y Almacenes\n\nExperiencia\n"
              "Coordinadora de Distribución - Empresa X (2018-2022)\nAnalista de Compras - Empresa Y\n")
        p = A.profile(cv, ar=AR)
        self.assertEqual(p["level"], "jefatura")
        ids = [t for t, _ in p["areas"]]
        self.assertEqual(ids[0], "operaciones.logistica")
        self.assertIn("operaciones.compras", ids)
        self.assertEqual(p["areas"][0][1], 1.0)

    def test_level_from_seniority_when_no_headline_level(self):
        p = A.profile("Juan\nContabilidad\n", seniority="senior", ar=AR)
        self.assertEqual(p["level"], "senior")

    def test_skills_only(self):
        p = A.profile("texto sin cargos", skills=["python", "django", "postgresql", "docker"], ar=AR)
        self.assertEqual(p["areas"][0][0].split(".")[0], "tecnologia")


class TestPass(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.con = sqlite3.connect(os.path.join(self.tmp, "t.db"))
        self.con.executescript(
            "CREATE TABLE jobs (id TEXT PRIMARY KEY, title TEXT, department TEXT, is_open INTEGER, last_seen TEXT, "
            "first_seen TEXT);"
            "CREATE TABLE job_skills (job_id TEXT PRIMARY KEY, skills TEXT, checked_at TEXT);")
        rows = [("a:1", "Jefe de Almacén", "Logística", 1), ("a:2", "Senior Data Engineer", "", 1),
                ("a:3", "Engineer", "", 1), ("a:4", "Closed Recruiter", "", 0)]
        for jid, t, d, o in rows:
            self.con.execute("INSERT INTO jobs VALUES (?,?,?,?,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z')",
                             (jid, t, d, o))
        self.con.execute("INSERT INTO job_skills VALUES ('a:3', ?, '2026-12-01T00:00:00Z')",
                         (json.dumps(["python", "django", "postgresql", "docker"]),))
        self.con.commit()
        area_pass.ensure_schema(self.con)

    def tearDown(self):
        self.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rows(self):
        return {r[0]: r[1:] for r in self.con.execute("SELECT job_id, area, spec, level, src FROM job_area")}

    def test_full_then_incremental(self):
        st = area_pass.run(self.con, log=lambda m: None)
        self.assertEqual((st["mode"], st["checked"], st["complete"]), ("all", 3, True))
        r = self.rows()
        self.assertEqual(r["a:1"], ("operaciones", "operaciones.logistica", "jefatura", "title"))
        self.assertEqual(r["a:2"], ("tecnologia", "tecnologia.datos", "senior", "title"))
        self.assertEqual(r["a:3"][0], "tecnologia")
        self.assertEqual(r["a:3"][3], "skills")
        self.assertNotIn("a:4", r)
        st = area_pass.run(self.con, log=lambda m: None)
        self.assertEqual((st["mode"], st["checked"]), ("incremental", 0))

    def test_changed_title_reclassified(self):
        area_pass.run(self.con, log=lambda m: None)
        self.con.execute("UPDATE jobs SET title='Contador Senior', last_seen='2099-01-01T00:00:00Z' WHERE id='a:1'")
        self.con.commit()
        st = area_pass.run(self.con, log=lambda m: None)
        self.assertEqual(st["checked"], 1)
        self.assertEqual(self.rows()["a:1"][1], "finanzas.contabilidad")

    def test_rules_change_forces_full_run(self):
        area_pass.run(self.con, log=lambda m: None)
        area_pass._write(self.con, lambda c: area_pass._meta(c, "rules_version", "old"))
        self.assertEqual(area_pass.run(self.con, log=lambda m: None)["mode"], "all")

    def test_time_box_resumes(self):
        old = area_pass.BATCH
        area_pass.BATCH = 1
        try:
            calls = {"n": 0}
            real = _time.time

            def fake():  # the deadline passes after the first batch
                calls["n"] += 1
                return real() + (1000 if calls["n"] > 2 else 0)
            area_pass.time.time = fake
            st = area_pass.run(self.con, log=lambda m: None, deadline=real() + 10)
        finally:
            area_pass.time.time = real
            area_pass.BATCH = old
        self.assertFalse(st["complete"])
        st2 = area_pass.run(self.con, log=lambda m: None)
        self.assertIn("resumed_from", st2)
        self.assertTrue(st2["complete"])
        self.assertEqual(len(self.rows()), 3)

    def test_prunes_deleted_jobs(self):
        area_pass.run(self.con, log=lambda m: None)
        self.con.execute("DELETE FROM jobs WHERE id='a:2'")
        self.con.execute("UPDATE jobs SET last_seen='2099-01-01T00:00:00Z'")
        self.con.commit()
        self.assertEqual(area_pass.run(self.con, log=lambda m: None)["pruned"], 1)

    def test_without_job_skills_table(self):
        self.con.execute("DROP TABLE job_skills")
        self.con.commit()
        st = area_pass.run(self.con, log=lambda m: None)
        self.assertEqual(st["checked"], 3)
        self.assertIsNone(self.rows()["a:3"][0])


class TestEvalFloor(unittest.TestCase):
    """The hand-labelled eval sets stay above the documented precision (guards against a rules regression)."""

    def test_precision_floor(self):
        sys.path.insert(0, os.path.join(HERE, "area_eval"))
        import eval_area
        import io
        from contextlib import redirect_stdout
        for name in ("tuning", "heldout", "heldout2"):
            with redirect_stdout(io.StringIO()):
                st = eval_area.evaluate(name)
            self.assertGreaterEqual(st["a_ok"] / st["a_pred"], 0.85, name)
            self.assertGreaterEqual(st["l_ok"] / st["l_pred"], 0.85, name)


if __name__ == "__main__":
    unittest.main()
