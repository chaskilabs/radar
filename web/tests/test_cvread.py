"""Tests for the /para-ti CV file reader (tools/cvread.src.js, shipped as static/cvread.*.js), run in node on the
synthetic CV corpus of tests/cv_formats (every format gives the clean TXT's profile) and on small hand-made edge
cases (encodings, RTF escapes, Word HTML saved as .doc, junk). Skipped when node is not installed.

Run from radar/web:  python -m pytest -q tests/test_cvread.py
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.dirname(HERE)
FMT = os.path.join(HERE, "cv_formats")
sys.path.insert(0, FMT)
NODE = shutil.which("node")


def extract(paths, *flags):
    d = tempfile.mkdtemp()
    try:
        out = os.path.join(d, "o.json")
        subprocess.run([NODE, os.path.join(FMT, "run_extract.mjs"), out, *flags, *paths], check=True, timeout=300,
                       cwd=WEB)
        with open(out, encoding="utf-8") as fh:
            return {r["file"]: r for r in json.load(fh)}
    finally:
        shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(NODE, "node not installed")
class TestCorpus(unittest.TestCase):
    """Every fixture format against the clean TXT of the same CV (tests/cv_formats/eval_formats.py has the table)."""

    @classmethod
    def setUpClass(cls):
        import eval_formats
        cls.E = eval_formats
        files = sorted(glob.glob(os.path.join(FMT, "files", "*")))
        cls.rows = extract(files)
        cls.ref = {f.split(".")[0]: r for f, r in cls.rows.items() if f.count(".") == 1 and f.endswith(".txt")}

    def test_corpus_complete(self):
        self.assertEqual(len(self.ref), 6)
        kinds = {r["kind"] for r in self.rows.values()}
        for k in ("pdf", "docx", "odt", "doc", "rtf", "html", "md", "txt", "pages", "image"):
            self.assertIn(k, kinds)

    def test_text_formats_give_the_txt_profile(self):
        for f, r in self.rows.items():
            if r["code"]:
                continue
            m = self.E.compare(self.ref[f.split(".")[0]], r)
            with self.subTest(f):
                self.assertEqual((m["skill_p"], m["skill_r"]), (1.0, 1.0), (m["missing"], m["extra"]))
                self.assertTrue(m["titles"] and m["langs"] and m["level"] and m["area1"] and m["years"])
                self.assertGreaterEqual(m["order"], 0.95)   # RTF/DOC fixtures move the e-mail into a field

    def test_two_columns_read_one_after_the_other(self):
        old = extract([os.path.join(FMT, "files", f) for f in self.rows if f.endswith(".2col.pdf")], "--stream-order")
        for f, r in old.items():
            ref = self.ref[f.split(".")[0]]["text"]
            new = self.E.order_score(ref, self.rows[f]["text"])
            self.assertGreaterEqual(new, 0.99, f)
            self.assertGreater(new, self.E.order_score(ref, r["text"]) + 0.05, f)   # the old reader interleaved
        t = self.rows["cv2_es_marketing_2col.2col.pdf"]["text"]
        self.assertLess(t.index("Inglés intermedio"), t.index("Especialista en marketing digital con"))

    def test_codes(self):
        want = {"cv1_es_backend.password.pdf": "password", "cv1_es_backend.nopreview.pages": "pages"}
        for f, code in want.items():
            self.assertEqual(self.rows[f]["code"], code, f)
        for f, r in self.rows.items():
            if f.endswith(".scan.pdf"):
                self.assertEqual(r["code"], "scanned", f)      # no OCR in node
            elif f.rsplit(".", 1)[1] in ("png", "jpg", "webp"):
                self.assertEqual(r["code"], "ocr-off", f)

    def test_docx_text_box_once_and_header(self):
        t = self.rows["cv5_es_contador_tables.docx"]["text"]
        self.assertEqual(t.count("Inglés intermedio"), 1)       # mc:Choice read, mc:Fallback copy skipped
        self.assertTrue(t.startswith("Persona Ficticia Cinco"))  # the page header part
        self.assertIn("SAP Business One", t)                      # table cell

    def test_odt_and_rtf_details(self):
        self.assertNotIn("Comentario interno", self.rows["cv1_es_backend.odt"]["text"])   # annotation
        self.assertTrue(self.rows["cv5_es_contador_tables.odt"]["text"].startswith("Persona Ficticia Cinco"))
        for f in ("cv1_es_backend.rtf", "cv2_es_marketing_2col.rtf"):        # \'hh and \uN escapes
            t = self.rows[f]["text"]
            self.assertNotIn("HYPERLINK", t)
            self.assertNotIn("Calibri", t)
            self.assertNotIn("89504e47", t)
            self.assertIn("@example.com", t)
        self.assertIn("Bogotá", self.rows["cv2_es_marketing_2col.rtf"]["text"])

    def test_doc_fields_and_pieces(self):
        for f in ("cv1_es_backend.doc", "cv2_es_marketing_2col.doc", "cv4_pt_rh_2col.doc"):
            t = self.rows[f]["text"]
            self.assertNotIn("HYPERLINK", t)
            self.assertIn("@example.com", t)
        self.assertIn("São Paulo", self.rows["cv4_pt_rh_2col.doc"]["text"])   # an all-UTF-16 file
        self.assertIn("Perú", self.rows["cv1_es_backend.doc"]["text"])        # cp1252 piece


BS = chr(92)  # a backslash (keeps RTF escapes readable without raw-string pitfalls)
RTF = ("{{{BS}rtf1{BS}ansi{BS}ansicpg1252{{{BS}fonttbl{{{BS}f0 Arial;}}}}{{{BS}*{BS}unknowndest ignorar esto}}"
       "{{{BS}*{BS}generator X;}}Gesti{BS}'f3n de proyectos {BS}u8364?100 y {BS}uc0{BS}u233 xito con Python{BS}par"
       "{{{BS}field{{{BS}*{BS}fldinst HYPERLINK x}}{{{BS}fldrslt enlace}}}}{BS}tab fin {{{BS}bin4 {BIN}}}del texto"
       "{BS}par Experiencia en ventas consultivas y CRM Salesforce{BS}par}}").format(BS=BS, BIN="".join(map(chr, range(4))))


@unittest.skipUnless(NODE, "node not installed")
class TestEdgeCases(unittest.TestCase):
    CASES = {
        "a.txt": "Gestión de proyectos, análisis de datos y atención al cliente en Perú y Colombia.\n".encode("cp1252"),
        "b.txt": "Experiência profissional em recrutamento e seleção de pessoal, São Paulo.\n".encode("utf-16-le"),
        "c.txt": "﻿Desarrolladora con experiencia en React y Node.js en Lima, Perú.\n".encode("utf-8"),
        "d.rtf": RTF.encode("latin-1"),
        "e.doc": ("<html xmlns:o='urn:schemas-microsoft-com:office:office'><head><style>p{}</style>"
                  "<title>CV</title></head><body><p class=MsoNormal>Contadora con experiencia en NIIF y "
                  "conciliaciones bancarias&nbsp;en Quito</p><script>var x='Kubernetes'</script>"
                  "<p>Manejo de SAP y Excel avanzado &amp; Power&#160;BI</p></body></html>").encode("utf-8"),
        "f.doc": rb"{\rtf1\ansi Vendedor con experiencia en ventas al por mayor, CRM y negociaci\'f3n comercial.\par}",
        "g.md": ("# Persona\n\n**Analista de datos** con [SQL](https://example.com) y `Python`.\n\n"
                 "| Herramienta | Nivel |\n|---|---|\n| Power BI | Avanzado |\n\n* Tableau\n* Excel\n").encode("utf-8"),
        "h.bin": bytes(range(256)) * 4,
        "i.txt": b"",
        "j.html": ("<!DOCTYPE html><html><head><meta charset='windows-1252'></head><body><h1>Enfermera</h1>"
                   "<ul><li>Atención de urgencias y triage</li><li>Curaciones</li></ul></body></html>").encode("cp1252"),
    }

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        paths = []
        for name, data in cls.CASES.items():
            p = os.path.join(cls.d, name)
            with open(p, "wb") as fh:
                fh.write(data)
            paths.append(p)
        z = os.path.join(cls.d, "k.docx")   # a docx whose text is an altChunk (HTML) part
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("word/document.xml", '<w:document xmlns:w="w"><w:body><w:altChunk/></w:body></w:document>')
            zf.writestr("word/afchunk.htm", "<html><body><p>Ingeniero civil con AutoCAD, Civil 3D y gestión de "
                                            "obras de construcción</p></body></html>")
        paths.append(z)
        cls.rows = extract(paths)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def text(self, f):
        r = self.rows[f]
        self.assertIsNone(r["code"], f)
        return r["text"]

    def test_encodings(self):
        self.assertIn("Gestión de proyectos", self.text("a.txt"))
        self.assertIn("Experiência profissional", self.text("b.txt"))
        self.assertTrue(self.text("c.txt").startswith("Desarrolladora"))
        self.assertIn("atención al cliente en Perú", self.text("a.txt"))

    def test_rtf(self):
        t = self.text("d.rtf")
        self.assertIn("Gestión de proyectos €100 y éxito con Python", t)
        self.assertNotIn("ignorar", t)
        self.assertNotIn("HYPERLINK", t)
        self.assertIn("enlace\tfin del texto", t)
        self.assertEqual(self.rows["f.doc"]["kind"], "rtf")
        self.assertIn("negociación comercial", self.text("f.doc"))

    def test_html_and_markdown(self):
        t = self.text("e.doc")
        self.assertEqual(self.rows["e.doc"]["kind"], "html")
        self.assertIn("conciliaciones bancarias en Quito", t)
        self.assertIn("Excel avanzado & Power BI", t)
        self.assertNotIn("Kubernetes", t)
        self.assertNotIn("p{}", t)
        self.assertIn("- Atención de urgencias y triage", self.text("j.html"))
        m = self.text("g.md")
        self.assertIn("Analista de datos con SQL y Python.", m)
        self.assertIn("Power BI\tAvanzado", m)
        self.assertNotIn("https://", m)
        self.assertNotIn("---", m)
        self.assertIn("Civil 3D", self.text("k.docx"))

    def test_junk_and_empty(self):
        self.assertEqual(self.rows["h.bin"]["code"], "unknown")
        self.assertEqual(self.rows["i.txt"]["code"], "empty")


if __name__ == "__main__":
    unittest.main()
