"""Expiry, scheduling, exclusion, truncation and Workable feed rules (no network)."""
import gzip
import io
import os
import re
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

import crawl
import db as dbm
from net import FetchError
from policy import EXCLUDED_BOARDS, SOURCE_POLICY
from sources import REGISTRY, workable_feed
from sources.common import Batch, build_job, STORE_DESC_CAP

FX = os.path.join(os.path.dirname(__file__), "fixtures")
ISO_RX = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
T0 = "2026-12-01T00:00:00Z"


def job(slug="acme", jid="1", desc="Some text", source="greenhouse", title="Data Engineer"):
    return build_job(source, slug, jid, title=title, company_name="Acme", url=f"https://x/{slug}/{jid}",
                     workplace="remote", locations=["Remote, US"], description=desc, posted_at=T0)


class FakeSource:
    """Stands in for an ATS module: fetch() raises or returns what the test sets."""

    def __init__(self, source="greenhouse"):
        self.source = source
        self.result = None  # list of job ids, or an int HTTP status to raise
        self.complete = True
        self.calls = 0
        self.alive = {}  # url -> True/False/None for check_job

    def fetch(self, slug, client=None, **kw):
        self.calls += 1
        if isinstance(self.result, int):
            raise FetchError(self.result, "https://x/" + slug)
        b = Batch({"id": i} for i in self.result)
        b.complete = self.complete
        return b

    def normalize(self, raw, slug, company_name=None):
        return job(slug, raw["id"], source=self.source)

    def check_job(self, url, slug, client):
        return self.alive.get(url)


class Base(unittest.TestCase):
    def setUp(self):
        self.con = dbm.connect(":memory:")
        self.fake = FakeSource()
        self.p = mock.patch.dict(REGISTRY, {"greenhouse": self.fake})
        self.p.start()
        dbm.save_company(self.con, "greenhouse", "acme", "found", 200)
        self.con.commit()

    def tearDown(self):
        self.p.stop()

    def crawl_at(self, when, **kw):
        with mock.patch("crawl.now_iso", return_value=when):
            return crawl.crawl_board(self.con, None, "greenhouse", "acme", log=lambda m: None, **kw)

    def open_jobs(self):
        return self.con.execute("SELECT COUNT(*) FROM jobs WHERE is_open=1").fetchone()[0]

    def company(self, *cols):
        return self.con.execute(f"SELECT {','.join(cols)} FROM companies WHERE ats='greenhouse' AND slug='acme'").fetchone()


class GoneBoards(Base):
    def setUp(self):
        super().setUp()
        self.fake.result = ["1", "2"]
        self.crawl_at(T0)

    def test_gone_needs_two_404_at_least_20h_apart(self):
        self.fake.result = 404
        self.crawl_at("2026-12-01T06:00:00Z")
        self.assertEqual(self.open_jobs(), 2)
        self.assertEqual(self.company("gone_first_at", "next_due_at", "status"),
                         ("2026-12-01T06:00:00Z", "2026-12-02T02:00:00Z", "found"))
        self.crawl_at("2026-12-01T20:00:00Z")  # second 404 only 14 h later: does not count
        self.assertEqual(self.open_jobs(), 2)
        self.assertEqual(self.company("status")[0], "found")
        st = crawl.new_stats()
        self.crawl_at("2026-12-02T02:00:00Z", stats=st)  # 20 h after the first
        self.assertEqual(self.open_jobs(), 0)
        self.assertEqual(self.company("status")[0], "gone")
        self.assertEqual((st["closed_gone"], st["boards_gone"]), (2, 1))
        self.assertEqual(crawl.due_boards(self.con, now="2027-01-01T00:00:00Z"), [])  # never scheduled again

    def test_410_counts_like_404(self):
        self.fake.result = 410
        self.crawl_at("2026-12-01T06:00:00Z")
        self.crawl_at("2026-12-02T07:00:00Z")
        self.assertEqual(self.company("status")[0], "gone")

    def test_429_5xx_network_robots_never_close(self):
        for i, status in enumerate([429, 500, 503, -1, -3, 429, 502]):
            self.fake.result = status
            self.crawl_at(f"2026-12-0{2 + i}T00:00:00Z")
        self.assertEqual(self.open_jobs(), 2)
        self.assertEqual(self.company("status", "gone_first_at"), ("found", None))

    def test_inconclusive_error_between_404s_does_not_reset(self):
        self.fake.result = 404
        self.crawl_at("2026-12-01T06:00:00Z")
        self.fake.result = 429
        self.crawl_at("2026-12-01T12:00:00Z")
        self.assertEqual(self.company("gone_first_at")[0], "2026-12-01T06:00:00Z")
        self.assertEqual(self.open_jobs(), 2)

    def test_success_resets_the_streak(self):
        self.fake.result = 404
        self.crawl_at("2026-12-01T06:00:00Z")
        self.fake.result = ["1", "2"]
        self.crawl_at("2026-12-01T12:00:00Z")
        self.assertIsNone(self.company("gone_first_at")[0])
        self.fake.result = 404
        self.crawl_at("2026-12-02T03:00:00Z")  # 21 h after the first 404, but a success came between
        self.assertEqual(self.open_jobs(), 2)
        self.assertEqual(self.company("status")[0], "found")

    def test_429_retries_in_an_hour(self):
        self.fake.result = 429
        self.crawl_at("2026-12-01T06:00:00Z")
        self.assertEqual(self.company("next_due_at")[0], "2026-12-01T07:00:00Z")


class PartialBoards(Base):
    def test_partial_closes_only_verified_listings(self):
        self.fake.result = ["1", "2", "3"]
        self.crawl_at(T0)
        self.fake.result, self.fake.complete = ["1"], False
        self.fake.alive = {"https://x/acme/2": False, "https://x/acme/3": None}
        st = crawl.new_stats()
        self.crawl_at("2026-12-01T06:00:00Z", stats=st)
        state = dict(self.con.execute("SELECT id, is_open FROM jobs"))
        self.assertEqual(state, {"greenhouse:acme:1": 1, "greenhouse:acme:2": 0, "greenhouse:acme:3": 1})
        self.assertEqual((st["closed_missing"], st["closed_verified"]), (0, 1))
        self.assertEqual(self.company("crawl_status")[0], "partial")

    def test_partial_alive_check_refreshes_last_seen(self):
        self.fake.result = ["1", "2"]
        self.crawl_at(T0)
        self.fake.result, self.fake.complete = ["1"], False
        self.fake.alive = {"https://x/acme/2": True}
        self.crawl_at("2026-12-01T06:00:00Z")
        self.assertEqual(self.con.execute("SELECT last_seen FROM jobs WHERE id='greenhouse:acme:2'").fetchone()[0],
                         "2026-12-01T06:00:00Z")

    def test_complete_fetch_closes_missing_at_once(self):
        self.fake.result = ["1", "2"]
        self.crawl_at(T0)
        self.fake.result = ["1"]
        self.crawl_at("2026-12-01T06:00:00Z")
        self.assertEqual(self.open_jobs(), 1)


class UnchangedSkip(Base):
    def test_unchanged_raw_is_touched_not_normalized(self):
        self.fake.result = ["1", "2"]
        self.crawl_at(T0)
        with mock.patch.object(self.fake, "normalize", wraps=self.fake.normalize) as norm:
            self.fake.result = ["1", "2", "3"]
            st = crawl.new_stats()
            self.crawl_at("2026-12-01T06:00:00Z", stats=st)
            self.assertEqual(norm.call_count, 1)  # only the new posting
        self.assertEqual((st["jobs"], st["new"]), (3, 1))
        seen = {r[0] for r in self.con.execute("SELECT last_seen FROM job_sources")}
        self.assertEqual(seen, {"2026-12-01T06:00:00Z"})
        self.assertEqual(self.con.execute("SELECT COUNT(DISTINCT last_seen) FROM jobs").fetchone()[0], 1)


class StaleSweep(unittest.TestCase):
    def setUp(self):
        self.con = dbm.connect(":memory:")

    def test_iso_cutoffs(self):
        for v in (dbm.visible_cutoff(), dbm.iso_ago(14 * 24), dbm.iso_shift(1, T0)):
            self.assertRegex(v, ISO_RX)  # never sqlite's 'YYYY-MM-DD HH:MM:SS'
        self.assertEqual(dbm.visible_cutoff("2026-12-04T00:00:00Z"), "2026-12-01T00:00:00Z")

    def test_close_after_14_days_only(self):
        dbm.upsert_jobs(self.con, [job(jid="old")], "2026-11-05T00:00:00Z")
        dbm.upsert_jobs(self.con, [job(jid="mid")], "2026-11-07T00:00:01Z")
        n, nj = dbm.sweep_stale(self.con, now="2026-11-21T00:00:00Z")  # cutoff 2026-11-07T00:00:00Z
        state = dict(self.con.execute("SELECT id, is_open FROM jobs"))
        self.assertEqual(state, {"greenhouse:acme:old": 0, "greenhouse:acme:mid": 1})
        self.assertEqual(n, 1)
        self.assertEqual(self.con.execute("SELECT is_open FROM job_sources WHERE source_id='greenhouse:acme:old'")
                         .fetchone()[0], 0)

    def test_merged_job_stays_open_while_one_source_is_fresh(self):
        a, b = job(jid="1"), job(slug="acme", jid="X", source="jazzhr")
        dbm.upsert_jobs(self.con, [a], "2026-11-01T00:00:00Z")
        dbm.upsert_jobs(self.con, [b], "2026-11-20T00:00:00Z")
        dbm.sweep_stale(self.con, now="2026-11-21T00:00:00Z")
        self.assertEqual(self.con.execute("SELECT is_open FROM jobs").fetchone()[0], 1)

    def test_view_hides_after_72h(self):
        dbm.upsert_jobs(self.con, [job(jid="fresh")], dbm.iso_ago(71))
        dbm.upsert_jobs(self.con, [job(jid="stale", title="Other")], dbm.iso_ago(73))
        got = dict(self.con.execute("SELECT id, stale FROM jobs_v"))
        self.assertEqual(got, {"greenhouse:acme:fresh": 0, "greenhouse:acme:stale": 1})
        visible = [r[0] for r in self.con.execute("SELECT id FROM jobs WHERE is_open=1 AND last_seen >= ?",
                                                  (dbm.visible_cutoff(),))]
        self.assertEqual(visible, ["greenhouse:acme:fresh"])


class Tiers(unittest.TestCase):
    NOW = "2026-12-31T00:00:00Z"

    def test_tier_rules(self):
        t = crawl.tier_for
        self.assertEqual(t(5, "2026-12-25T00:00:00Z", "2026-10-01T00:00:00Z", self.NOW), ("hot", 1.0))
        self.assertEqual(t(101, None, "2026-12-30T00:00:00Z", self.NOW), ("hot", 1.0))
        self.assertEqual(t(100, None, "2026-12-30T00:00:00Z", self.NOW), ("warm", 6.0))
        self.assertEqual(t(5, "2026-12-20T00:00:00Z", "2026-10-01T00:00:00Z", self.NOW), ("warm", 6.0))
        self.assertEqual(t(5, None, "2026-10-01T00:00:00Z", self.NOW), ("quiet", 24.0))
        self.assertEqual(t(5, "2026-11-01T00:00:00Z", "2026-10-01T00:00:00Z", self.NOW), ("quiet", 24.0))
        self.assertEqual(t(5, None, "2026-12-15T00:00:00Z", self.NOW), ("warm", 6.0))  # too new to be quiet

    def test_new_listing_makes_board_hot_but_not_on_first_crawl(self):
        con = dbm.connect(":memory:")
        fake = FakeSource()
        dbm.save_company(con, "greenhouse", "acme", "found", 200)
        with mock.patch.dict(REGISTRY, {"greenhouse": fake}):
            fake.result = ["1"]
            with mock.patch("crawl.now_iso", return_value=T0):
                crawl.crawl_board(con, None, "greenhouse", "acme", log=lambda m: None)
            row = con.execute("SELECT tier, next_due_at, last_new_at FROM companies WHERE slug='acme'").fetchone()
            self.assertEqual(row, ("warm", "2026-12-01T06:00:00Z", None))
            fake.result = ["1", "2"]
            with mock.patch("crawl.now_iso", return_value="2026-12-01T06:00:00Z"):
                crawl.crawl_board(con, None, "greenhouse", "acme", log=lambda m: None)
            row = con.execute("SELECT tier, next_due_at, last_new_at FROM companies WHERE slug='acme'").fetchone()
            self.assertEqual(row, ("hot", "2026-12-01T07:00:00Z", "2026-12-01T06:00:00Z"))

    def test_due_order_most_overdue_first(self):
        con = dbm.connect(":memory:")
        for slug, due in [("a", "2026-12-01T05:00:00Z"), ("b", "2026-12-01T01:00:00Z"), ("c", None),
                          ("d", "2026-12-02T00:00:00Z")]:
            dbm.save_company(con, "greenhouse", slug, "found", 200)
            con.execute("UPDATE companies SET next_due_at=? WHERE slug=?", (due, slug))
        dbm.save_company(con, "dover", "x", "census", 200)
        got = [s for _, s, _ in crawl.due_boards(con, now="2026-12-01T06:00:00Z")]
        self.assertEqual(got, ["c", "b", "a"])
        forced = [s for _, s, _ in crawl.due_boards(con, now="2026-12-01T06:00:00Z", force=4)]
        self.assertEqual(forced, ["c", "b", "a", "d"])

    def test_init_schedule(self):
        con = dbm.connect(":memory:")
        dbm.save_company(con, "ashby", "big", "found", 200)
        con.execute("UPDATE companies SET jobs_count=500, last_crawled_at=?, first_crawled_at=? WHERE slug='big'", (T0, T0))
        crawl.init_schedule(con, now=T0)
        self.assertEqual(con.execute("SELECT tier, next_due_at FROM companies WHERE slug='big'").fetchone(),
                         ("hot", "2026-12-01T01:00:00Z"))

    def test_host_groups(self):
        self.assertEqual(crawl.host_key("greenhouse", "acme"), "greenhouse")
        self.assertEqual(crawl.host_key("workday", "nvidia.wd5/Site"), "workday:nvidia.wd5")
        self.assertEqual(crawl.host_key("workday", "nvidia.wd5/Other"), "workday:nvidia.wd5")


class Exclusion(Base):
    def test_excluded_board_is_skipped_and_closed(self):
        self.fake.result = ["1", "2"]
        self.crawl_at(T0)
        n, nj = dbm.exclude_board(self.con, "greenhouse", "acme", "aggregator: test")
        self.assertEqual((n, nj), (2, 2))
        self.assertEqual(self.open_jobs(), 0)
        calls = self.fake.calls
        self.assertIsNone(self.crawl_at("2026-12-01T06:00:00Z"))
        self.assertEqual(self.fake.calls, calls)  # never fetched
        dbm.save_company(self.con, "greenhouse", "acme", "found", 200)  # a re-probe cannot un-exclude
        self.assertEqual(self.company("status", "status_reason"), ("excluded", "aggregator: test"))
        self.assertEqual(crawl.due_boards(self.con, now="2027-01-01T00:00:00Z"), [])

    def test_policy_list_applied_on_connect(self):
        self.assertIn(("lever", "jobgether"), EXCLUDED_BOARDS)
        con = dbm.connect(":memory:")
        dbm.upsert_jobs(con, [job(slug="jobgether", source="lever")], T0)
        self.assertEqual(dbm.apply_exclusions(con), 1)
        self.assertEqual(con.execute("SELECT is_open FROM jobs").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT status FROM companies WHERE slug='jobgether'").fetchone()[0], "excluded")
        self.assertEqual(dbm.apply_exclusions(con), 0)  # idempotent

    def test_ai_train_signals_recorded(self):
        for s in ("teamtailor", "lever", "workable"):
            self.assertEqual(SOURCE_POLICY[s].get("ai_train"), "no")


class Truncation(unittest.TestCase):
    def test_classify_reads_full_text_before_cut(self):
        d = "Lorem ipsum dolor sit amet. " * 200 + " You must reside in Peru to apply."
        j = build_job("greenhouse", "acme", "1", title="Data Engineer", workplace="remote", locations=["Remote"],
                      description=d, url="https://x/1")
        self.assertGreater(len(d), 5000)
        self.assertEqual(len(j["description_text"]), STORE_DESC_CAP)
        self.assertEqual(j["eligibility_countries"], ["PE"])  # the phrase sits after char 5000
        self.assertIn("reside in Peru", j["evidence"])

    def test_listing_only_refresh_keeps_detail_fields(self):
        con = dbm.connect(":memory:")
        full = build_job("workday", "t.wd1/s", "R1", title="Analyst", locations=["Remote"], workplace="remote",
                         description="You must reside in Peru.", url="https://t.wd1/job/1")
        dbm.upsert_jobs(con, [full], T0)
        bare = build_job("workday", "t.wd1/s", "R1", title="Analyst", locations=["2 Locations"], workplace="remote",
                         description="", url="https://t.wd1/job/1")
        dbm.upsert_jobs(con, [bare], "2026-12-01T06:00:00Z")
        row = con.execute("SELECT description_text, eligibility_countries, last_seen FROM jobs").fetchone()
        self.assertEqual(row, ("You must reside in Peru.", '["PE"]', "2026-12-01T06:00:00Z"))

    def test_slim_writes_new_file_and_keeps_original(self):
        d = tempfile.mkdtemp()
        try:
            src, out = os.path.join(d, "jobs.db"), os.path.join(d, "jobs.slim.db")
            con = dbm.connect(src)
            j = job(desc="")
            dbm.upsert_jobs(con, [j], T0)
            con.execute("UPDATE jobs SET description_text=?", ("é" * 9000,))
            con.commit()
            con.close()
            dbm.slim(src, out, log=lambda m: None)
            c1 = sqlite3.connect(src)
            c2 = sqlite3.connect(out)
            self.assertEqual(c1.execute("SELECT length(description_text) FROM jobs").fetchone()[0], 9000)
            self.assertEqual(c2.execute("SELECT length(description_text) FROM jobs").fetchone()[0], 4000)
            self.assertEqual(c2.execute("SELECT COUNT(*) FROM job_sources").fetchone()[0], 1)
            c1.close()
            c2.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


class FakeResp(io.BytesIO):
    def __init__(self, data, gz=True):
        super().__init__(gzip.compress(data) if gz else data)
        self.headers = {"Content-Encoding": "gzip"} if gz else {}


class FakeFeedClient:
    def __init__(self, data, gz=True):
        self.data, self.gz, self.calls = data, gz, 0

    def open_stream(self, url, headers=None):
        self.calls += 1
        assert headers and "gzip" in headers.get("Accept-Encoding", "")
        return FakeResp(self.data, self.gz)


def feed_bytes():
    with open(os.path.join(FX, "workable_feed.xml"), "rb") as f:
        return f.read()


class CutResp(FakeResp):
    def read(self, n=-1):
        import http.client
        b = super().read(n if n and n > 0 else 64)
        if self.tell() > 300:
            raise http.client.IncompleteRead(b"")
        return b


class WorkableFeed(unittest.TestCase):
    def test_cut_download_closes_nothing(self):
        con = dbm.connect(":memory:")
        crawl.run_workable_feed(con, FakeFeedClient(feed_bytes()), log=lambda m: None, now=T0)
        c = FakeFeedClient(feed_bytes())
        c.open_stream = lambda url, headers=None: CutResp(feed_bytes())
        st = crawl.run_workable_feed(con, c, log=lambda m: None, now="2026-12-01T02:00:00Z")
        self.assertEqual(st["closed_missing"], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM jobs WHERE is_open=1").fetchone()[0], 3)
        self.assertEqual(con.execute("SELECT last_status FROM feeds").fetchone()[0], "partial")

    def test_parser_streams_jobs(self):
        _, stream, ok = workable_feed.open_feed(FakeFeedClient(feed_bytes()))
        self.assertTrue(ok)
        r = workable_feed.FeedReader(stream)
        recs = list(r)
        self.assertTrue(r.complete)
        self.assertEqual(len(recs), 3)
        self.assertEqual(recs[0]["company"], "Tech Firefly")
        self.assertEqual(workable_feed.shortcode(recs[0]), "F44ED9E40A")
        self.assertEqual(workable_feed.slug_for(recs[0]), "tech-firefly")
        self.assertEqual(workable_feed.feed_date(recs[0]["date"]), "2021-07-28T10:24:17Z")

    def test_cut_stream_is_not_complete(self):
        data = feed_bytes()
        r = workable_feed.FeedReader(io.BytesIO(data[: data.index(b"</job>", 2000) + 6]))
        with self.assertRaises(Exception):
            list(r)
        self.assertFalse(r.complete)

    def test_dtd_refused(self):
        evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><source><job><title>&a;</title></job></source>'
        with self.assertRaises(Exception):
            list(workable_feed.FeedReader(io.BytesIO(evil)))

    def test_normalize(self):
        recs = list(workable_feed.FeedReader(io.BytesIO(feed_bytes())))
        j = workable_feed.normalize(recs[1], workable_feed.slug_for(recs[1]))
        self.assertEqual(j["id"], "workable:andes-labs-s-a:AB12CD34EF")
        self.assertEqual(j["url"], "https://apply.workable.com/j/AB12CD34EF")  # never altered
        self.assertEqual(j["workplace"], "remote")
        self.assertEqual(sorted(j["eligibility_countries"]), ["AR", "CL", "PE"])
        self.assertEqual(j["posted_at"], "2026-12-01T09:00:00Z")
        self.assertEqual(j["source_label"], "Workable")

    def _db(self):
        con = dbm.connect(":memory:")
        dbm.save_company(con, "workable", "huggingface", "found", 200)
        hf = build_job("workable", "huggingface", "BOARD00001", title="Board Job", url="https://apply.workable.com/huggingface/j/BOARD00001/")
        dbm.upsert_jobs(con, [hf], T0)
        return con

    def test_feed_run_upserts_skips_board_jobs_and_closes_only_feed_jobs(self):
        con = self._db()
        st = crawl.run_workable_feed(con, FakeFeedClient(feed_bytes()), log=lambda m: None, now=T0)
        self.assertEqual((st["feed_jobs"], st["new"]), (2, 2))
        ids = {r[0] for r in con.execute("SELECT id FROM jobs WHERE is_open=1")}
        self.assertEqual(ids, {"workable:tech-firefly:F44ED9E40A", "workable:andes-labs-s-a:AB12CD34EF",
                               "workable:huggingface:BOARD00001"})
        self.assertEqual(con.execute("SELECT status, name FROM companies WHERE slug='andes-labs-s-a'").fetchone(),
                         ("feed", "Andes Labs S.A."))
        # next hour: one feed job gone from a complete feed; the board job is not the feed's to close
        data = re.sub(rb"<job>\s*<title><!\[CDATA\[System Engineer.*?</job>", b"", feed_bytes(), flags=re.S)
        st = crawl.run_workable_feed(con, FakeFeedClient(data), log=lambda m: None, now="2026-12-01T01:00:00Z")
        state = dict(con.execute("SELECT id, is_open FROM jobs"))
        self.assertEqual(state["workable:tech-firefly:F44ED9E40A"], 0)
        self.assertEqual(state["workable:huggingface:BOARD00001"], 1)
        self.assertEqual(st["closed_missing"], 1)

    def test_feed_at_most_once_per_hour_and_incomplete_closes_nothing(self):
        con = self._db()
        crawl.run_workable_feed(con, FakeFeedClient(feed_bytes()), log=lambda m: None, now=T0)
        c = FakeFeedClient(b"")
        crawl.run_workable_feed(con, c, log=lambda m: None, force=True, now="2026-12-01T00:59:00Z")
        self.assertEqual(c.calls, 0)
        data = feed_bytes()
        cut = data[: data.index(b"</job>") + 6]  # first job only, no closing </source>
        st = crawl.run_workable_feed(con, FakeFeedClient(cut), log=lambda m: None, now="2026-12-01T01:00:00Z")
        self.assertEqual(st["closed_missing"], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM jobs WHERE is_open=1").fetchone()[0], 3)
        self.assertEqual(con.execute("SELECT last_status FROM feeds").fetchone()[0], "partial")


class ParallelRun(unittest.TestCase):
    def test_run_due_crawls_due_boards_in_threads_and_records_run(self):
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "jobs.db")
            con = dbm.connect(path)
            for ats in ("greenhouse", "ashby"):
                for slug in ("a", "b"):
                    dbm.save_company(con, ats, slug, "found", 200)
            con.execute("UPDATE companies SET next_due_at='2999-01-01T00:00:00Z' WHERE ats='ashby' AND slug='b'")
            con.commit()
            fakes = {"greenhouse": FakeSource("greenhouse"), "ashby": FakeSource("ashby")}
            for f in fakes.values():
                f.result = ["1", "2"]
            with mock.patch.dict(REGISTRY, fakes):
                st, due = crawl.run_due(path, max_minutes=1, feed=False, log=lambda m: None)
            self.assertEqual(due, 3)
            self.assertEqual((st["boards"], st["jobs"], st["new"]), (3, 6, 6))
            self.assertEqual(set(st["per"]), {"greenhouse", "ashby"})
            run = crawl.start_run(con, "due")
            crawl.finish_run(con, run, st, due, 0)
            self.assertEqual(con.execute("SELECT boards_crawled, jobs_new FROM crawl_runs WHERE id=?", (run,)).fetchone(),
                             (3, 6))
            nd = con.execute("SELECT next_due_at FROM companies WHERE ats='greenhouse' AND slug='a'").fetchone()[0]
            self.assertRegex(nd, ISO_RX)
            con.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
