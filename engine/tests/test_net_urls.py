"""net.safe_url: URLs with non-ASCII paths/queries (DHL's Spanish job paths) are sent percent-encoded,
already-encoded URLs are left alone, hosts go out in IDNA; robots.txt matches the encoded path."""
import unittest

from net import Body, Client, Robots, safe_url


class SafeUrl(unittest.TestCase):
    def test_non_ascii_path_and_query(self):
        u = "https://careers.dhl.com/amer/es/trabajo/123/Coordinador-de-Logística-y-Operación?pais=Perú&x=1"
        self.assertEqual(safe_url(u), "https://careers.dhl.com/amer/es/trabajo/123/"
                                      "Coordinador-de-Log%C3%ADstica-y-Operaci%C3%B3n?pais=Per%C3%BA&x=1")

    def test_idempotent_on_encoded_urls(self):
        for u in ("https://a.example/x%C3%AD/a%20b?q=a%2Fb&r=%7E",
                  "https://a.example/jobs/?a=1&b=2;c=3",
                  "https://h.example/job/Lima-Jefe-de-Planta/123456/",
                  "https://epvw.fa.us6.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
                  "?onlyData=true&finder=findReqs;siteNumber=CX_1,limit=25,offset=0"):
            self.assertEqual(safe_url(u), u)
        once = safe_url("https://a.example/año dos/ñ?q=café con leche")
        self.assertEqual(safe_url(once), once)
        self.assertEqual(once, "https://a.example/a%C3%B1o%20dos/%C3%B1?q=caf%C3%A9%20con%20leche")

    def test_lone_percent_and_space(self):
        self.assertEqual(safe_url("https://a.example/100%/x y"), "https://a.example/100%25/x%20y")
        self.assertEqual(safe_url("https://a.example/a%2"), "https://a.example/a%252")

    def test_idna_host_port_and_fragment(self):
        self.assertEqual(safe_url("https://bücher.example:8443/ñ#top"), "https://xn--bcher-kva.example:8443/%C3%B1")
        self.assertEqual(safe_url("https://Example.COM/Path"), "https://example.com/Path")  # path case kept
        self.assertEqual(safe_url(""), "")


class TransportGetsEncodedUrl(unittest.TestCase):
    def test_request_and_robots(self):
        sent = []

        class C(Client):
            def _raw(self, url, method="GET", data=None, headers=None):
                url = safe_url(url)
                sent.append(url)
                if url.endswith("/robots.txt"):
                    b = Body(b"User-agent: *\nDisallow: /privado/a\xc3\xb1o\n")
                    b.content_type = "text/plain; charset=utf-8"
                    return 200, b
                return 200, Body(b"ok")

        c = C(min_interval=0)
        st, _ = c.request("https://dhl.example/es/trabajo/Logística")
        self.assertEqual(st, 200)
        self.assertEqual(sent[-1], "https://dhl.example/es/trabajo/Log%C3%ADstica")
        sent[-1].encode("ascii")  # urllib needs ASCII
        # a robots rule written with a raw non-ASCII char blocks the encoded URL, either spelling
        self.assertEqual(c.request("https://dhl.example/privado/año/1")[0], -3)
        self.assertEqual(c.request("https://dhl.example/privado/a%C3%B1o/1")[0], -3)

    def test_robots_pattern_encoded(self):
        r = Robots("User-agent: *\nDisallow: /apply\nDisallow: /búsqueda*\nAllow: /job/\n", "JobRadarResearch/0.1")
        self.assertFalse(r.allowed("/b%C3%BAsqueda?q=x"))
        self.assertFalse(r.allowed("/apply/123"))
        self.assertTrue(r.allowed("/job/Lima-Analista/1/"))


if __name__ == "__main__":
    unittest.main()
