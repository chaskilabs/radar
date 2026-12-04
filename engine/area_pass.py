"""Area pass: functional area, specialty and level per open job (engine/areamatch.py, rules only, no AI).

    python area_pass.py --db data/jobs.db              # incremental: jobs new, re-seen or re-skilled since the last run
    python area_pass.py --db data/jobs.db --all        # every open job (fingerprint-unchanged jobs are still skipped)
    python area_pass.py --db data/jobs.db --max-minutes 5

Run it AFTER skills_pass: it reads job_skills.skills (the skills fallback). Writes only its own tables (job_area,
area_meta). Same pattern as skills_pass.py: batches read by primary key, short write transactions with lock retries,
incremental by fingerprint over (rules version, title, department, skills). The rules version is a hash of
engine/skills/areas.json plus areamatch.CODE_VERSION, so a rules change re-classifies every open job once; a run cut
by the time box resumes from its cursor (area_meta.all_cursor) on the next run.

Reads only small columns (title and department sit before description_text in the row), so a full run is cheap.
"""
import argparse
import datetime as _dt
import hashlib
import json
import sqlite3
import sys
import time

import areamatch

BATCH = 2000

SCHEMA = """
CREATE TABLE IF NOT EXISTS job_area (
  job_id TEXT PRIMARY KEY,
  area TEXT,              -- engine/skills/areas.json area id, or NULL (unknown)
  spec TEXT,              -- 'area.specialty' id, or NULL
  level TEXT,             -- practicas|junior|analista|senior|jefatura|gerencia|direccion, or NULL
  src TEXT,               -- where the area came from: title|dept|skills, or NULL
  checked_at TEXT,
  fp TEXT                 -- sha1(rules version, title, department, skills); skip the job when unchanged
);
CREATE INDEX IF NOT EXISTS job_area_area ON job_area(area);
CREATE INDEX IF NOT EXISTS job_area_spec ON job_area(spec);
CREATE TABLE IF NOT EXISTS area_meta (key TEXT PRIMARY KEY, value TEXT);
"""


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fingerprint(version, title, department, skills):
    h = hashlib.sha1()
    for part in (version, title, department, skills):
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
        r = con.execute("SELECT value FROM area_meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None
    con.execute("INSERT INTO area_meta (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))


def _skill_list(raw):
    try:
        v = json.loads(raw or "[]")
    except ValueError:
        return []
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def run(con, mode="incremental", log=print, deadline=None, ar=None):
    """mode: 'all' | 'incremental'. deadline: time.time() value after which no new batch starts (the run then reports
    complete=False and keeps its cursor, so the next run resumes). Returns stats."""
    ensure_schema(con)
    ar = ar or areamatch.load()
    skill_cat = areamatch.default_skill_cat()
    has_skills = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_skills'").fetchone()
    started = now_iso()
    t0 = time.time()
    since = None
    if mode == "incremental":
        since = _meta(con, "last_run_started")
        if since is None or _meta(con, "rules_version") != ar.version:
            mode, since = "all", None
    stats = {"mode": mode, "since": since, "rules": ar.version, "checked": 0, "skipped_unchanged": 0, "complete": True}
    last = ""
    cur = _meta(con, "all_cursor") or ""
    if cur.startswith(ar.version + "|"):  # a run of the same rules was cut short: resume there
        last = cur.split("|", 1)[1]
        stats["resumed_from"] = last
    skills_col = "s.skills" if has_skills else "NULL"
    join = " LEFT JOIN job_skills s ON s.job_id = j.id" if has_skills else ""
    cache = {}
    while True:
        if deadline and time.time() > deadline:
            stats["complete"] = False
            break
        sql = ("SELECT j.id, j.title, j.department, " + skills_col + ", a.fp FROM jobs j" + join
               + " LEFT JOIN job_area a ON a.job_id = j.id WHERE j.is_open = 1 AND j.id > ?")
        params = [last]
        if mode != "all":
            sql += (" AND (a.job_id IS NULL OR j.last_seen >= ? OR j.first_seen >= ?"
                    + (" OR s.checked_at >= ?" if has_skills else "") + ")")
            params += [since, since] + ([since] if has_skills else [])
        rows = con.execute(sql + " ORDER BY j.id LIMIT ?", params + [BATCH]).fetchall()
        if not rows:
            break
        last = rows[-1][0]
        ts = now_iso()
        out = []
        for jid, title, dept, skills, old in rows:
            fp = fingerprint(ar.version, title, dept, skills)
            if fp == old:
                stats["skipped_unchanged"] += 1
                continue
            key = (title, dept, skills)
            c = cache.get(key)
            if c is None:
                c = areamatch.classify(title, dept, _skill_list(skills), ar=ar, skill_cat=skill_cat)
                if len(cache) > 50000:
                    cache.clear()
                cache[key] = c
            out.append((jid, c["area"], c["spec"], c["level"], c["src"], ts, fp))
        cursor = ar.version + "|" + last

        def save(c, out=out, cursor=cursor):
            if out:
                c.executemany(
                    "INSERT INTO job_area (job_id, area, spec, level, src, checked_at, fp) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(job_id) DO UPDATE SET area=excluded.area, spec=excluded.spec, level=excluded.level, "
                    "src=excluded.src, checked_at=excluded.checked_at, fp=excluded.fp", out)
            _meta(c, "all_cursor", cursor)
        _write(con, save)
        if out:
            stats["checked"] += len(out)
            if stats["checked"] % 50000 < len(out):
                log(f"  area: {stats['checked']} checked ({time.time() - t0:.0f} s)")

    def finish(c):
        if stats["complete"]:
            stats["pruned"] = c.execute("DELETE FROM job_area WHERE job_id NOT IN (SELECT id FROM jobs)").rowcount
            c.execute("DELETE FROM area_meta WHERE key='all_cursor'")
            # an interrupted incremental run resumed from its cursor: the next incremental run must still look back
            # to the oldest start, so keep the earlier timestamp when one was cut short
            prev_cut = _meta(c, "cut_started")
            _meta(c, "last_run_started", prev_cut or started)
            c.execute("DELETE FROM area_meta WHERE key='cut_started'")
            _meta(c, "rules_version", ar.version)
        elif _meta(c, "cut_started") is None:
            _meta(c, "cut_started", started)
        stats["seconds"] = round(time.time() - t0, 1)
        _meta(c, "last_run_stats", json.dumps(stats))
    _write(con, finish)
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="data/jobs.db")
    ap.add_argument("--all", action="store_true", help="check every open job (unchanged fingerprints are skipped)")
    ap.add_argument("--max-minutes", type=float, default=0, help="stop starting batches after N minutes")
    a = ap.parse_args(argv)
    con = connect(a.db)
    deadline = time.time() + a.max_minutes * 60 if a.max_minutes else None
    print(json.dumps(run(con, "all" if a.all else "incremental", deadline=deadline), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
