import datetime as dt
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import company_report as C  # noqa: E402

TODAY = dt.date(2026, 12, 3).toordinal()


def iso(days_ago):
    return dt.date.fromordinal(TODAY - days_ago).isoformat() + "T00:00:00Z"


class TestMath(unittest.TestCase):
    def test_median(self):
        self.assertEqual(C.median([3, 1, 2]), 2)
        self.assertEqual(C.median([4, 1, 3, 2]), 2.5)
        self.assertIsNone(C.median([]))
        self.assertEqual(C.median([None, 5]), 5)

    def test_pct(self):
        self.assertEqual(C.pct(1, 3), 33.3)
        self.assertIsNone(C.pct(0, 0))

    def test_company_stats(self):
        rows = [
            {"company_name": "Acme", "eligibility_scope": "countries", "salary_min": 10, "salary_max": None,
             "posted_at": iso(10), "first_seen": iso(1), "posted_precision": "exact", "last_seen": "2026-12-03T01",
             "lang": "en", "ghost": 0},
            {"company_name": "Acme", "eligibility_scope": "unknown", "salary_min": None, "salary_max": None,
             "posted_at": iso(100), "first_seen": iso(1), "posted_precision": "exact", "last_seen": "2026-12-03T05",
             "lang": "en", "ghost": 1},
            {"company_name": "Acme Inc", "eligibility_scope": "global", "salary_min": None, "salary_max": 9,
             "posted_at": None, "first_seen": iso(70), "posted_precision": "unknown", "last_seen": "2026-12-02",
             "lang": "es", "ghost": 1},
            {"company_name": "Acme", "eligibility_scope": None, "salary_min": None, "salary_max": None,
             "posted_at": iso(30), "first_seen": iso(1), "posted_precision": "exact", "last_seen": None,
             "lang": None, "ghost": None},
        ]
        s = C.company_stats(rows, TODAY)
        self.assertEqual(s["name"], "Acme")
        self.assertEqual(s["open_jobs"], 4)
        self.assertEqual(s["pct_eligibility_stated"], 50.0)   # countries + global; None counts as unknown
        self.assertEqual(s["pct_salary_published"], 50.0)
        self.assertEqual(s["median_days_open"], 50.0)          # days 10, 100, 70, 30
        self.assertEqual(s["pct_open_over_60d"], 50.0)         # 100 and 70
        self.assertEqual(s["pct_ghost"], 66.7)                 # 2 of 3 known
        self.assertEqual(s["languages"], {"en": 2, "es": 1})
        self.assertEqual(s["last_seen"], "2026-12-03T05")

    def test_global_medians(self):
        cs = [{"pct_eligibility_stated": 10, "pct_salary_published": 0, "median_days_open": 5,
               "pct_open_over_60d": 0, "pct_ghost": None},
              {"pct_eligibility_stated": 30, "pct_salary_published": 50, "median_days_open": 15,
               "pct_open_over_60d": 20, "pct_ghost": 10}]
        g = C.global_medians(cs)
        self.assertEqual(g["pct_eligibility_stated"], 20)
        self.assertEqual(g["pct_ghost"], 10)


class TestBuild(unittest.TestCase):
    def test_build_groups_filters_and_never_leaks_text(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE jobs (id TEXT, source TEXT, company_slug TEXT, company_name TEXT, "
                    "eligibility_scope TEXT, salary_min REAL, salary_max REAL, posted_at TEXT, first_seen TEXT, "
                    "posted_precision TEXT, last_seen TEXT, is_open INTEGER, description_text TEXT)")
        rows = []
        for i in range(6):
            rows.append((f"a{i}", "lever", "acme", "Acme", "unknown" if i < 3 else "countries", None, None,
                         iso(i * 20), iso(1), "exact", "2026-12-03", 1, "SECRET TEXT"))
        for i in range(2):
            rows.append((f"b{i}", "ashby", "tiny", "Tiny", "global", 1, 2, iso(1), iso(1), "exact", "2026-12-03",
                         1, "SECRET TEXT"))
        rows.append(("a9", "lever", "acme", "Acme", "global", None, None, iso(1), iso(1), "exact", "x", 0, ""))
        con.executemany("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        rep = C.build(con, min_jobs=5, today=TODAY)
        self.assertEqual(rep["n_companies"], 1)
        c = rep["companies"][0]
        self.assertEqual((c["source"], c["slug"], c["open_jobs"]), ("lever", "acme", 6))
        self.assertEqual(c["pct_eligibility_stated"], 50.0)
        self.assertIsNone(c["pct_ghost"])                       # no job_quality table
        self.assertEqual(rep["all_open_jobs"]["jobs"], 8)
        self.assertNotIn("SECRET", repr(rep))


if __name__ == "__main__":
    unittest.main()
