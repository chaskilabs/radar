"""discover.py: SURT slug parsing, block skipping, cluster.idx search, candidate dedupe, probe.
No network: Common Crawl files and ATS answers are faked in memory."""
import gzip
import json
import os
import unittest

import db as dbm
import discover as d

FX = os.path.join(os.path.dirname(__file__), "fixtures")


class SlugFromSurt(unittest.TestCase):
    def s(self, ats, key):
        r = d.slug_from_surt(ats, key)
        return r[0] if r else None

    def test_path_boards(self):
        self.assertEqual(self.s("greenhouse", "io,greenhouse,boards)/acme/jobs/123"), "acme")
        self.assertEqual(self.s("greenhouse", "io,greenhouse,job-boards)/acme-co"), "acme-co")
        self.assertEqual(self.s("lever", "co,lever,jobs)/binance/0f1e?lever-source=x"), "binance")
        self.assertEqual(self.s("ashby", "com,ashbyhq,jobs)/openrouter/application"), "openrouter")
        self.assertEqual(self.s("workable", "com,workable,apply)/huggingface/j/abc"), "huggingface")

    def test_greenhouse_embed_uses_for_param(self):
        self.assertEqual(self.s("greenhouse", "io,greenhouse,boards)/embed/job_board?b=1&for=foo-bar"), "foo-bar")
        self.assertIsNone(self.s("greenhouse", "io,greenhouse,boards)/embed/job_board?b=1"))

    def test_rejects_ats_pages_and_files(self):
        for ats, key in [("ashby", "com,ashbyhq,jobs)/api/non-user-graphql"),
                         ("ashby", "com,ashbyhq,jobs)/b/x"),
                         ("lever", "co,lever,jobs)/robots.txt"),
                         ("greenhouse", "io,greenhouse,boards)/favicon.ico"),
                         ("greenhouse", "io,greenhouse,boards)/"),
                         ("workable", "com,workable,apply)/j/abcdef"),
                         ("lever", "co,lever,jobs)/a%20b")]:
            self.assertIsNone(self.s(ats, key), key)

    def test_subdomain_boards(self):
        self.assertEqual(self.s("recruitee", "com,recruitee,bunq)/o/engineer"), "bunq")
        self.assertEqual(self.s("teamtailor", "com,teamtailor,career)/jobs"), None)  # Teamtailor's own site
        self.assertEqual(self.s("teamtailor", "com,teamtailor,acme)/jobs"), "acme")
        self.assertEqual(self.s("personio", "de,personio,jobs,acme)/xml"), "acme")
        self.assertIsNone(self.s("personio", "de,personio,jobs)/"))
        self.assertIsNone(self.s("recruitee", "com,recruitee,www)/pricing"))
        self.assertIsNone(self.s("recruitee", "com,recruitee,a,b)/"))  # nested subdomain

    def test_workday_slug_format_and_locale(self):
        self.assertEqual(self.s("workday", "com,myworkdayjobs,wd5,nvidia)/en-us/nvidiaexternalcareersite/job/x"),
                         "nvidia.wd5/nvidiaexternalcareersite")
        self.assertEqual(self.s("workday", "com,myworkdayjobs,wd1,intel)/external"), "intel.wd1/external")
        self.assertEqual(self.s("workday", "com,myworkdayjobs,wd103,acme)/fr-fr/careers/details/y"),
                         "acme.wd103/careers")
        self.assertIsNone(self.s("workday", "com,myworkdayjobs,www)/x"))
        self.assertIsNone(self.s("workday", "com,myworkdayjobs,wd1,intel)/wday/cxs/intel/external/jobs"))
        self.assertIsNone(self.s("workday", "com,myworkdayjobs,wd1,intel)/robots.txt"))

    def test_port_is_ignored(self):
        self.assertEqual(self.s("recruitee", "com,recruitee,bunq:443)/"), "bunq")


class SameBoard(unittest.TestCase):
    def test_skip_only_when_the_boundary_is_pinned(self):
        g = "io,greenhouse,boards)/"
        self.assertTrue(d.same_board("greenhouse", g + "acme/jobs/1", g + "acme/jobs/9"))
        self.assertFalse(d.same_board("greenhouse", g + "acme/jobs/1", g + "acme1/jobs/9"))
        # "/acme" pins nothing: "/acme-co" sorts between "/acme" and "/acme/jobs/9"
        self.assertFalse(d.same_board("greenhouse", g + "acme", g + "acme/jobs/9"))
        self.assertTrue(sorted([g + "acme", g + "acme-co", g + "acme/jobs/9"])[1] == g + "acme-co")

    def test_subdomains_and_workday(self):
        self.assertTrue(d.same_board("recruitee", "com,recruitee,bunq)/a", "com,recruitee,bunq)/z"))
        self.assertFalse(d.same_board("recruitee", "com,recruitee,bunq)/a", "com,recruitee,bunqx)/a"))
        # Workday never skips: the locale segment means two keys of one site are not contiguous
        w = "com,myworkdayjobs,wd5,nvidia)/"
        self.assertFalse(d.same_board("workday", w + "en-us/site/a", w + "en-us/site/b"))


def cluster_line(key, fname, off, length, n):
    return f"{key} 20261110000000\t{fname}\t{off}\t{length}\t{n}"


class FakeCC:
    """Serves byte ranges of in-memory files like data.commoncrawl.org does."""

    def __init__(self, files):
        self.files, self.size, self.requests, self.bytes = files, len(files["cluster.idx"]), 0, 0

    def get(self, name, start, end):
        self.requests += 1
        return self.files[name][start:end + 1]


def cdx_block(keys):
    lines = "".join(f"{k} 20261110000000 {json.dumps({'url': 'x', 'status': '200'})}\n" for k in keys)
    return gzip.compress(lines.encode())


class ClusterIndex(unittest.TestCase):
    def setUp(self):
        g = "io,greenhouse,boards)/"
        blocks = [
            ["com,zzz)/a", "com,zzz)/b", g + "alpha/jobs/1"],          # starts before the host
            [g + "beta/jobs/1", g + "beta/jobs/2"],                    # beta only (skippable)
            [g + "beta/jobs/3", g + "gamma", g + "gamma/jobs/1"],      # spans a boundary
            [g + "zeta/jobs/1", "io,greenhouse,www)/"],                # last one with host keys
            ["io,greenhouse,www)/x"],                                   # past the host
        ]
        cdx, lines, off = b"", [], 0
        filler = [cluster_line(f"aa,{i:05d})/", "cdx-00000.gz", 0, 1, i) for i in range(3000)]
        for i, b in enumerate(blocks):
            data = cdx_block(b)
            lines.append(cluster_line(b[0], "cdx-00001.gz", off, len(data), i))
            cdx += data
            off += len(data)
        idx = ("\n".join(filler + lines) + "\n").encode()
        self.cc = FakeCC({"cluster.idx": idx, "cdx-00001.gz": cdx})
        self.g = g

    def test_binary_search_finds_host_blocks(self):
        entries = d.cluster_entries(self.cc, self.g, log=lambda m: None)
        self.assertEqual([e[0] for e in entries],
                         ["com,zzz)/a", self.g + "beta/jobs/1", self.g + "beta/jobs/3", self.g + "zeta/jobs/1",
                          "io,greenhouse,www)/x"])

    def test_harvest_skips_single_board_blocks_and_counts(self):
        before = self.cc.requests
        found = d.harvest_prefix(self.cc, "greenhouse", self.g, log=lambda m: None)
        self.assertEqual(set(found), {"alpha", "beta", "gamma", "zeta"})
        self.assertEqual(found["beta"], 3000 + 1)  # skipped block counted as 3000, plus one key
        self.assertEqual(found["gamma"], 2)
        self.assertGreater(self.cc.requests, before)

    def test_keys_from_block(self):
        self.assertEqual(list(d.keys_from_block(cdx_block(["a)/x", "b)/y"]))), ["a)/x", "b)/y"])

    def test_parse_cluster_line(self):
        self.assertEqual(d.parse_cluster_line("k 2026\tcdx-00003.gz\t10\t20\t7"), ("k", "cdx-00003.gz", 10, 20))
        self.assertIsNone(d.parse_cluster_line("garbage"))


class Candidates(unittest.TestCase):
    def setUp(self):
        self.con = dbm.connect(":memory:")
        dbm.save_company(self.con, "ashby", "OpenRouter", "found", 200)
        dbm.save_company(self.con, "ashby", "deadco", "not_found", 404)
        self.con.commit()

    def test_dedupe_against_companies_case_insensitive(self):
        new = d.save_candidates(self.con, "ashby", {"openrouter": 5, "deadco": 9, "newco": 3, "big": 50}, "cc:x")
        self.assertEqual(new, 2)
        self.assertEqual(d.pending(self.con, "ashby", 10), ["big", "newco"])  # biggest first
        self.assertEqual(d.pending(self.con, "lever", 10), [])

    def test_resave_keeps_max_hits_and_is_idempotent(self):
        d.save_candidates(self.con, "ashby", {"newco": 3}, "cc:a")
        d.save_candidates(self.con, "ashby", {"newco": 7}, "cc:b")
        d.save_candidates(self.con, "ashby", {"newco": 2}, "cc:c")
        row = self.con.execute("SELECT hits, origin FROM discovery_candidates WHERE slug='newco'").fetchone()
        self.assertEqual(row, (7, "cc:a"))


class FakeClient:
    def __init__(self, routes):
        self.routes, self.calls, self.requests = routes, [], 0

    def get_json(self, url):
        self.calls.append(url)
        for k, (s, b) in self.routes.items():
            if url.startswith(k):
                return s, (json.loads(b) if s == 200 else None)
        return 404, None


class ProbeAndCrawl(unittest.TestCase):
    def setUp(self):
        self.con = dbm.connect(":memory:")
        with open(os.path.join(FX, "ashby_openrouter.json"), encoding="utf-8") as f:
            self.board = f.read()

    def test_ashby_fetch_is_the_probe(self):
        cl = FakeClient({"https://api.ashbyhq.com/posting-api/job-board/openrouter": (200, self.board)})
        st, n = d.probe_and_crawl(self.con, cl, "ashby", "openrouter", {}, log=lambda m: None)
        self.assertEqual(st, "found")
        self.assertGreater(n, 0)
        self.assertEqual(len(cl.calls), 1)  # one GET confirmed and crawled the board
        self.assertEqual(self.con.execute("SELECT status FROM companies WHERE ats='ashby' AND slug='openrouter'")
                         .fetchone()[0], "found")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM jobs WHERE company_slug='openrouter' AND is_open=1")
                         .fetchone()[0], n)

    def test_missing_board_is_saved_as_not_found(self):
        cl = FakeClient({})
        st, n = d.probe_and_crawl(self.con, cl, "ashby", "nope", {}, log=lambda m: None)
        self.assertEqual((st, n), ("not_found", None))
        self.assertEqual(self.con.execute("SELECT status, http_status FROM companies WHERE slug='nope'").fetchone(),
                         ("not_found", 404))
        d.save_candidates(self.con, "ashby", {"nope": 1}, "cc")
        self.assertEqual(d.pending(self.con, "ashby", 5), [])  # never probed twice


if __name__ == "__main__":
    unittest.main()
