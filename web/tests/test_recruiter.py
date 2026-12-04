"""Jobs of boards marked companies.kind = 'recruiter' carry the plain-text note "Publicada por una
reclutadora" on the job row and the job page; other jobs do not; databases without the column work."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import queries as Q  # noqa: E402
import render as R  # noqa: E402
from tests.test_web import NOW, SCHEMA, job  # noqa: E402

NOTE = "Publicada por una reclutadora"


def build(path, with_kind=True):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    if with_kind:
        con.execute("ALTER TABLE companies ADD COLUMN kind TEXT")
    rows = [job("jsonld:niuro.io:jobs/abc", "Senior Data Engineer", "regions", regions=["LATAM"], source="jsonld"),
            job("ashby:acme:1", "Global Engineer", "global")]
    rows[0]["company_slug"] = "niuro.io"
    cols = list(rows[0])
    for r in rows:
        con.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", [r[c] for c in cols])
    if with_kind:
        con.execute("INSERT INTO companies (ats, slug, status, kind) VALUES ('jsonld', 'niuro.io', 'found', 'recruiter')")
        con.execute("INSERT INTO companies (ats, slug, status) VALUES ('ashby', 'acme', 'found')")
    con.commit()
    con.close()


class Recruiter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        Q._recruiters.clear()

    def tearDown(self):
        Q._recruiters.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def open(self, with_kind=True):
        path = os.path.join(self.tmp, f"jobs{int(with_kind)}.db")
        build(path, with_kind)
        con = Q.connect_ro(path)
        self.addCleanup(con.close)
        return con

    def test_row_and_page_labeled(self):
        con = self.open()
        _, jobs = Q.search(con, {}, per_page=10, now=NOW)
        by = {j["id"]: j for j in jobs}
        self.assertTrue(by["jsonld:niuro.io:jobs/abc"]["recruiter"])
        self.assertFalse(by["ashby:acme:1"]["recruiter"])
        row = R.atlas_job_row(by["jsonld:niuro.io:jobs/abc"], {}, 1, NOW)
        self.assertIn(f"<span>{NOTE}</span>", row)
        self.assertNotIn(NOTE, R.atlas_job_row(by["ashby:acme:1"], {}, 2, NOW))
        page = R.atlas_detail_page(Q.get_job(con, "jsonld:niuro.io:jobs/abc"), NOW)
        self.assertIn(NOTE, page)
        self.assertNotIn(NOTE, R.atlas_detail_page(Q.get_job(con, "ashby:acme:1"), NOW))
        self.assertTrue(Q.rows_by_ids(con, ["jsonld:niuro.io:jobs/abc"])[0]["recruiter"])
        self.assertTrue(Q.public_job(by["jsonld:niuro.io:jobs/abc"])["recruiter"])
        self.assertNotIn(chr(0x2014), NOTE)

    def test_database_without_kind_column(self):
        con = self.open(with_kind=False)
        _, jobs = Q.search(con, {}, per_page=10, now=NOW)
        self.assertEqual(len(jobs), 2)
        self.assertFalse(any(j["recruiter"] for j in jobs))


if __name__ == "__main__":
    unittest.main()
