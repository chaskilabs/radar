"""Draw the blind evaluation set for the area / level classifier from the local DB (read-only).

    python engine/tests/area_eval/sample.py            # writes tuning.json and heldout.json (titles only, no labels)
    python engine/tests/area_eval/sample.py heldout2   # a fresh split (another seed), no title of the first two

Stratified by detected ad language (job_quality.lang) and by a leadership word in the title, oversampling
Spanish / Portuguese and leadership titles. One job per normalised title; no title in both splits. Fixed seed,
so the draw is reproducible. Labels are added by hand afterwards (fields area, spec, level), before the
classifier is run on the set.
"""
import json
import os
import random
import re
import sqlite3
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.normpath(os.path.join(HERE, "..", "..", "data", "jobs.db"))
SEED = 20261204
LEAD = re.compile(r"\b(jefe|jefa|gerente|manager|head|director|directora|diretor|diretora|lead|leader|lider|"
                  r"supervisor|supervisora|coordinador|coordinadora|coordenador|coordenadora|vp|vice president|"
                  r"chief|ceo|cto|cfo|coo|gestor|gestora|encargado|encargada|responsable|subgerente|gerencia)\b")
# per split: (lang, leadership?) -> n
STRATA = {("es", True): 25, ("es", False): 35, ("pt", True): 15, ("pt", False): 20,
          ("en", True): 40, ("en", False): 45}


def norm(s):
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"\w+", s))


def main(fresh=None):
    used = set()
    if fresh:
        for name in ("tuning", "heldout"):
            with open(os.path.join(HERE, name + ".json"), encoding="utf-8") as fh:
                used |= {norm(r["title"]) for r in json.load(fh)}
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    pools = {k: [] for k in STRATA}
    seen = set()
    for jid, title, dept, company, lang in con.execute(
            "SELECT j.id, j.title, j.department, j.company_name, q.lang FROM jobs j JOIN job_quality q ON q.job_id = j.id "
            "WHERE j.is_open = 1 AND q.lang IN ('es', 'pt', 'en') ORDER BY j.id"):
        n = norm(title)
        if not n or n in seen or n in used:
            continue
        seen.add(n)
        key = (lang, bool(LEAD.search(n)))
        pools[key].append({"id": jid, "title": title, "department": dept or "", "company": company or "", "lang": lang})
    con.close()
    rnd = random.Random(SEED + (1 if fresh else 0))
    if fresh:
        rows = []
        for key, n in STRATA.items():
            rows += rnd.sample(pools[key], min(len(pools[key]), n))
        rnd.shuffle(rows)
        with open(os.path.join(HERE, fresh + ".json"), "w", encoding="utf-8") as fh:
            json.dump(rows, fh, ensure_ascii=False, indent=0)
        print(fresh, len(rows))
        return
    tuning, heldout = [], []
    for key, n in STRATA.items():
        pool = pools[key]
        pick = rnd.sample(pool, min(len(pool), 2 * n))
        tuning += pick[:n]
        heldout += pick[n:2 * n]
    for name, rows in (("tuning", tuning), ("heldout", heldout)):
        rnd.shuffle(rows)
        with open(os.path.join(HERE, name + ".json"), "w", encoding="utf-8") as fh:
            json.dump(rows, fh, ensure_ascii=False, indent=0)
        print(name, len(rows))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
