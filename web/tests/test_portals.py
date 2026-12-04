import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import portals as P  # noqa: E402
import render  # noqa: E402


class TestPortals(unittest.TestCase):
    def test_slug(self):
        self.assertEqual(P.slug("Jefe de Mejora Continua"), "jefe-de-mejora-continua")
        self.assertEqual(P.slug("  Analista  de Compras/Logística "), "analista-de-compras-logistica")
        self.assertEqual(P.slug("¿?"), "")

    def test_peru_formats(self):
        got = dict(P.links("Jefe de Mejora Continua", "PE"))
        self.assertEqual(got["Bumeran"], "https://www.bumeran.com.pe/empleos-busqueda-jefe-de-mejora-continua.html")
        self.assertEqual(got["Computrabajo"], "https://pe.computrabajo.com/trabajo-de-jefe-de-mejora-continua")
        self.assertEqual(got["Indeed"], "https://pe.indeed.com/jobs?q=Jefe+de+Mejora+Continua")
        self.assertEqual(got["LinkedIn"], "https://www.linkedin.com/jobs/search/?keywords=Jefe%20de%20Mejora%20Continua"
                                          "&location=Per%C3%BA")

    def test_country_coverage(self):
        self.assertEqual([n for n, _ in P.links("data", "CL")], ["Computrabajo", "Indeed", "LinkedIn"])
        self.assertEqual([n for n, _ in P.links("data", "FR")], ["LinkedIn"])  # no local Indeed site listed
        self.assertEqual([n for n, _ in P.links("data", None)], ["Indeed", "LinkedIn"])
        self.assertEqual(P.links("", "PE"), [])
        self.assertEqual(P.links("   ", None), [])

    def test_block_escapes_and_needs_keyword(self):
        self.assertEqual(render.atlas_portals({"pais": "PE"}), "")
        html = render.atlas_portals({"q": 'jefe "<x>"', "pais": "PE"})
        self.assertNotIn("<x>", html)
        self.assertIn('rel="nofollow noopener noreferrer"', html)
        self.assertNotIn("—", html)

    def test_referral_only_when_relevant_and_labeled(self):
        self.assertEqual(P.referral_links("contador"), [])
        self.assertEqual(P.referral_links("jefe de almacen"), [])
        self.assertEqual([n for n, _ in P.referral_links("Data Analyst")], ["micro1"])
        self.assertEqual([n for n, _ in P.referral_links("machine learning")], ["micro1"])
        self.assertEqual([n for n, _ in P.referral_links("traductor inglés")], ["micro1"])
        html = render.atlas_portals({"q": "python", "pais": "PE"})
        self.assertIn('rel="sponsored nofollow noopener noreferrer"', html)
        self.assertIn("(enlace de referido)", html)
        self.assertIn("puede recibir una comisión", html)
        self.assertNotIn("referido", render.atlas_portals({"q": "contador", "pais": "PE"}))
        self.assertNotIn("—", html)


if __name__ == "__main__":
    unittest.main()
