"""Anonymous usage counts for the owner panel. Standard library only.

What is kept: per-day counters such as ("vista", "/para-ti") or ("busqueda", "analista de datos"). Nothing else:
no IP address, no cookie, no user agent, no CV or profile, no per-person row.

Unique visitors per day are counted the way privacy-first analytics do it: sha256(daily secret + IP + user
agent), held in memory for the current day only. The secret is random, never written anywhere and replaced at
midnight UTC, so yesterday's hashes cannot be linked to today's or reversed. Only the count reaches disk. A
restart starts a new secret, so a restart mid-day may count a returning visitor twice.

Requests from obvious bots and monitors are not counted. Counters live in memory and are added to SQLite
(RADAR_USAGE_DB) every FLUSH_SECONDS; without a path they stay in memory (tests, local runs).
Free-text keys (search terms) are cut to MAX_KEY characters and dropped after KEEP_TEXT_DAYS.
"""
import hashlib
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter

FLUSH_SECONDS = 60
MAX_KEY = 60
MAX_KEYS_PER_KIND = 2_000     # distinct keys per kind per day in memory; later ones count as "(otros)"
MAX_VISITORS = 200_000        # hashes held for the current day
KEEP_TEXT_DAYS = 90
TEXT_KINDS = ("busqueda", "origen")
BOT_RX = re.compile(r"bot|crawl|spider|slurp|preview|monitor|uptime|curl|wget|python|httpclient|headless|"
                    r"scrap|fetch|java/|go-http|okhttp|axios|node-fetch|lighthouse|pingdom", re.I)

SCHEMA = """CREATE TABLE IF NOT EXISTS usage (
  day TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL,
  PRIMARY KEY (day, kind, key)) WITHOUT ROWID"""


def today(now=None):
    return time.strftime("%Y-%m-%d", time.gmtime(now if now is not None else time.time()))


def clean_key(s):
    return " ".join(str(s or "").lower().split())[:MAX_KEY]


def is_bot(user_agent):
    return not user_agent or bool(BOT_RX.search(user_agent))


class Usage:
    def __init__(self, path=None):
        self.path = path
        self.lock = threading.Lock()
        self.pending = Counter()           # (day, kind, key) -> n, not yet on disk
        self.keys = {}                     # (day, kind) -> set of keys seen in memory today (cap)
        self.day = today()
        self.salt = secrets.token_bytes(32)
        self.seen = set()
        self.last_flush = time.time()
        if path:
            with sqlite3.connect(path) as con:
                con.execute(SCHEMA)

    def _roll(self, day):
        if day != self.day:                # new UTC day: forget the secret and the hashes
            self.day, self.salt, self.seen = day, secrets.token_bytes(32), set()
            self.keys = {k: v for k, v in self.keys.items() if k[0] == day}

    def hit(self, kind, key="", now=None):
        day = today(now)
        key = clean_key(key)
        with self.lock:
            self._roll(day)
            ks = self.keys.setdefault((day, kind), set())
            if key not in ks:
                if len(ks) >= MAX_KEYS_PER_KIND:
                    key = "(otros)"
                ks.add(key)
            self.pending[(day, kind, key)] += 1
        self.maybe_flush(now)

    def visitor(self, ip, user_agent, now=None):
        """Counts one unique visitor per day per (ip, user agent); keeps neither."""
        day = today(now)
        with self.lock:
            self._roll(day)
            h = hashlib.sha256(self.salt + f"{ip}\n{user_agent}".encode("utf-8", "replace")).digest()[:12]
            if h in self.seen or len(self.seen) >= MAX_VISITORS:
                return
            self.seen.add(h)
            self.pending[(day, "visitantes", "")] += 1

    def maybe_flush(self, now=None):
        if (now if now is not None else time.time()) - self.last_flush >= FLUSH_SECONDS:
            self.flush(now)

    def flush(self, now=None):
        with self.lock:
            rows, self.pending = list(self.pending.items()), Counter()
            self.last_flush = now if now is not None else time.time()
        if not self.path or not rows:
            if not self.path:              # memory only: keep them readable
                with self.lock:
                    self.pending.update(dict(rows))
            return
        try:
            with sqlite3.connect(self.path, timeout=5) as con:
                con.executemany("INSERT INTO usage (day, kind, key, n) VALUES (?, ?, ?, ?) "
                                "ON CONFLICT (day, kind, key) DO UPDATE SET n = n + excluded.n",
                                [(d, k, key, n) for (d, k, key), n in rows])
                cutoff = today((now if now is not None else time.time()) - KEEP_TEXT_DAYS * 86400)
                con.execute(f"DELETE FROM usage WHERE kind IN ({','.join('?' * len(TEXT_KINDS))}) AND day < ?",
                            (*TEXT_KINDS, cutoff))
        except sqlite3.Error:
            with self.lock:                # disk busy or full: keep the counts for the next try
                self.pending.update(dict(rows))

    def report(self, days=14, top=20, now=None):
        """{"days": [{day, visitantes, vistas, busquedas, parati, clic_oferta, clic_portal}],
            "busquedas": [(term, n)], "origenes": [(origin, n)], "paginas": [(path, n)]} for the owner panel."""
        self.flush(now)
        t = now if now is not None else time.time()
        since = today(t - (days - 1) * 86400)
        since7 = today(t - 6 * 86400)
        if self.path:
            with sqlite3.connect(self.path, timeout=5) as con:
                rows = con.execute("SELECT day, kind, key, n FROM usage WHERE day >= ?", (since,)).fetchall()
        else:
            with self.lock:
                rows = [(d, k, key, n) for (d, k, key), n in self.pending.items() if d >= since]
        per_day = {}
        top_q, top_o, top_p = Counter(), Counter(), Counter()
        for d, kind, key, n in rows:
            r = per_day.setdefault(d, Counter())
            r[kind] += n
            if d >= since7:
                if kind == "busqueda":
                    top_q[key] += n
                elif kind == "origen":
                    top_o[key] += n
                elif kind == "vista":
                    top_p[key] += n
        out_days = [{"day": d, "visitantes": c["visitantes"], "vistas": c["vista"], "busquedas": c["busqueda"],
                     "parati": c["parati"], "clic_oferta": c["clic_oferta"], "clic_portal": c["clic_portal"],
                     "postular": c["postular"]}
                    for d, c in sorted(per_day.items(), reverse=True)]
        return {"days": out_days, "busquedas": top_q.most_common(top), "origenes": top_o.most_common(top),
                "paginas": top_p.most_common(top)}


if __name__ == "__main__":  # python usage.py /var/lib/radar/usage.db  -> the same report, as text
    import sys
    r = Usage(sys.argv[1] if len(sys.argv) > 1 else None).report()
    print("día         visit  vistas  búsq  para-ti  clic-oferta  clic-portal  postular")
    for d in r["days"]:
        print(f'{d["day"]}  {d["visitantes"]:5}  {d["vistas"]:6}  {d["busquedas"]:4}  {d["parati"]:7}  '
              f'{d["clic_oferta"]:11}  {d["clic_portal"]:11}  {d["postular"]:8}')
    for title, k in (("Búsquedas (7 días)", "busquedas"), ("Origen (7 días)", "origenes"), ("Páginas (7 días)", "paginas")):
        print("\n" + title)
        for key, n in r[k]:
            print(f"  {n:6}  {key}")
