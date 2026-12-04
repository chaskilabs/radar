"""Skills pass: skills, required / nice-to-have, job titles, seniority and years per open job.

    python skills_pass.py --db data/jobs.db             # incremental: jobs new or changed since the last run
    python skills_pass.py --db data/jobs.db --all       # every open job
    python skills_pass.py --db data/jobs.db --since 2026-12-03T00:00:00Z
    python skills_pass.py --db data/jobs.db --max-minutes 5

Writes only its own tables (job_skills, skills_meta); never touches jobs, job_sources or companies.
Same pattern as quality.py: batches of BATCH jobs read by primary key order, short write transactions with
lock retries (a crawl can write at the same time), incremental by text fingerprint. The fingerprint covers
title + description + the taxonomy version, so a new taxonomy re-extracts every job once.

Extraction is engine/skillmatch.py (deterministic dictionary + rules, no AI); job text is untrusted data
and is only tokenised and looked up in fixed tables.
"""
import argparse
import datetime as _dt
import hashlib
import json
import sqlite3
import sys
import time

import skillmatch

BATCH = 1000

SCHEMA = """
CREATE TABLE IF NOT EXISTS job_skills (
  job_id TEXT PRIMARY KEY,
  skills TEXT,            -- JSON list of skill ids (engine/skills/skills.json), most mentioned first
  required TEXT,          -- JSON list: skills in a requirements context
  nice TEXT,              -- JSON list: skills only in a nice-to-have context
  titles TEXT,            -- JSON list of title ids (engine/skills/titles.json)
  seniority TEXT,         -- intern|junior|mid|senior|staff|principal|lead|head|director|executive or NULL
  years_min INTEGER,      -- minimum years of experience asked, or NULL
  checked_at TEXT,
  text_fp TEXT            -- sha1(taxonomy version, title, description); skip the job when unchanged
);
CREATE TABLE IF NOT EXISTS skills_meta (key TEXT PRIMARY KEY, value TEXT);
"""


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def text_fp(version, title, description):
    h = hashlib.sha1()
    for part in (version, title, description):
        h.update((part or "").encode("utf-8", "replace"))
        h.update(b"\x00")
    return h.hexdigest()


def ensure_schema(con):
    con.executescript(SCHEMA)
    con.commit()


def connect(path):
    con = sqlite3.connect(path, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA cache_size=-8000")
    ensure_schema(con)
    return con


def _write(con, fn, tries=30):
    """Run fn(con) in one short transaction; retry while a crawl holds the write lock."""
    for i in range(tries):
        try:
            with con:
                return fn(con)
        except sqlite3.OperationalError as e:
            if ("locked" not in str(e) and "busy" not in str(e)) or i == tries - 1:
                raise
            time.sleep(min(30, 2 + i * 2))


def _meta(con, key, value=None):
    if value is None:
        r = con.execute("SELECT value FROM skills_meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None
    con.execute("INSERT INTO skills_meta (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))


def row_for(job_id, title, description, tax, ts, fp):
    r = skillmatch.extract(title, description, tax)
    ordered = sorted(r["skills"], key=lambda s: -r["skills"][s])  # stable: ties keep first-appearance order
    return (job_id, json.dumps(ordered), json.dumps(r["required"]), json.dumps(r["nice"]), json.dumps(r["titles"]),
            r["seniority"], r["years_min"], ts, fp)


def run(con, mode="incremental", since=None, log=print, deadline=None, tax=None):
    """mode: 'all' | 'incremental' | 'since'. deadline: time.time() value after which no new batch starts
    (the run then reports complete=False and does not move the incremental cursor; a full run saves its
    position in skills_meta.all_cursor and the next full run with the same taxonomy resumes there).
    Returns stats."""
    ensure_schema(con)
    tax = tax or skillmatch.load()
    started = now_iso()
    t0 = time.time()
    if mode == "incremental":
        since = _meta(con, "last_run_started")
        if since is None or _meta(con, "taxonomy_version") != tax.version:
            mode, since = "all", None
    stats = {"mode": mode, "since": since, "taxonomy": tax.version, "checked": 0, "skipped_unchanged": 0,
             "complete": True}
    last = ""
    if mode == "all":  # resume a full run that a time box cut short (same taxonomy only)
        cur = _meta(con, "all_cursor") or ""
        if cur.startswith(tax.version + "|"):
            last = cur.split("|", 1)[1]
            stats["resumed_from"] = last
    else:  # resume an incremental walk cut short (same since): its cycle start becomes last_run_started
        cur = (_meta(con, "inc_cursor") or "").split("|")
        if len(cur) == 4 and cur[0] == tax.version and cur[2] == str(since):
            started, last = cur[1], cur[3]
            stats["resumed_from"] = last
    while True:
        if deadline and time.time() > deadline:
            stats["complete"] = False
            break
        if mode == "all":
            rows = con.execute(
                "SELECT j.id, j.title, j.description_text, s.text_fp FROM jobs j LEFT JOIN job_skills s ON s.job_id = j.id "
                "WHERE j.is_open=1 AND j.id > ? ORDER BY j.id LIMIT ?", (last, BATCH)).fetchall()
        else:
            rows = con.execute(
                "SELECT j.id, j.title, j.description_text, s.text_fp FROM jobs j LEFT JOIN job_skills s ON s.job_id = j.id "
                "WHERE j.is_open=1 AND j.id > ? AND (s.job_id IS NULL OR j.last_seen >= ? OR j.first_seen >= ?) "
                "ORDER BY j.id LIMIT ?", (last, since, since, BATCH)).fetchall()
        if not rows:
            break
        last = rows[-1][0]
        ts = now_iso()
        out = []
        for jid, title, desc, old_fp in rows:
            fp = text_fp(tax.version, title, desc)
            if fp == old_fp:
                stats["skipped_unchanged"] += 1
                continue
            out.append(row_for(jid, title, desc, tax, ts, fp))
        cursor = tax.version + "|" + last

        def save(c, out=out, cursor=cursor):
            if out:
                c.executemany(
                    "INSERT INTO job_skills (job_id, skills, required, nice, titles, seniority, years_min, checked_at, "
                    "text_fp) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET skills=excluded.skills, "
                    "required=excluded.required, nice=excluded.nice, titles=excluded.titles, "
                    "seniority=excluded.seniority, years_min=excluded.years_min, checked_at=excluded.checked_at, "
                    "text_fp=excluded.text_fp", out)
            if mode == "all":
                _meta(c, "all_cursor", cursor)
            else:
                _meta(c, "inc_cursor", f"{tax.version}|{started}|{since}|{last}")
        _write(con, save)
        if out:
            stats["checked"] += len(out)
            if stats["checked"] % 20000 < len(out):
                log(f"  skills: {stats['checked']} checked ({time.time() - t0:.0f} s)")

    def finish(c):
        if stats["complete"]:
            stats["pruned"] = c.execute("DELETE FROM job_skills WHERE job_id NOT IN (SELECT id FROM jobs)").rowcount
            _meta(c, "last_run_started", started)
            _meta(c, "taxonomy_version", tax.version)
            c.execute("DELETE FROM skills_meta WHERE key IN ('all_cursor', 'inc_cursor')")
        stats["seconds"] = round(time.time() - t0, 1)
        _meta(c, "last_run_stats", json.dumps(stats))
    _write(con, finish)
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="data/jobs.db")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--all", action="store_true", help="check every open job (fingerprint-unchanged jobs are still skipped)")
    g.add_argument("--since", help="ISO timestamp: jobs seen or first seen since then")
    ap.add_argument("--max-minutes", type=float, default=0, help="stop starting batches after N minutes")
    a = ap.parse_args(argv)
    con = connect(a.db)
    mode = "all" if a.all else ("since" if a.since else "incremental")
    deadline = time.time() + a.max_minutes * 60 if a.max_minutes else None
    stats = run(con, mode, a.since, deadline=deadline)
    print(json.dumps(stats, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
