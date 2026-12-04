"""Precision / recall of skillmatch against the hand-labelled eval set.

    python tests/skills_eval/eval_skills.py                 # tune + heldout summary, error lists for tune
    python tests/skills_eval/eval_skills.py --split heldout --errors

eval_set.json stores, per job: id, title, lang, family, source, split (tune | heldout), the annotator's role,
seniority and years_min, and the gold skills as {"name", "status", "id"} where id is a taxonomy id, "OOV"
(a real skill the taxonomy does not cover) or "GENERIC" (too vague to be a CV skill: "Reporting",
"Documentation"; not scored). Descriptions are NOT stored: they are read from the jobs database by id.

Splits: tune (80 jobs, used to build the taxonomy), dev and dev2 (40 + 40 fresh jobs, each first measured blind
and then used for tuning), heldout (41 jobs; held out in the first version, then looked at in reports, so it is a
tuning split since 2026-12-03 v2), dev3, dev4, dev5 (40 fresh jobs each, sampled with a fixed seed, labelled blind,
measured blind, then used for tuning in v2), heldout2 (60 jobs: 25 en, 15 es, 8 pt, 6 de, 6 fr over 11 role
families, seeded sample of open jobs with 400+ character descriptions, excluding every earlier id; labelled blind
and evaluated ONCE at the end of v2, never used for tuning).
Label names are mapped to ids from the name alone (label_decisions.json, then an exact match against the taxonomy's
labels and terms); a name-only "jobid|name" decision overrides an ambiguous name ("Networking" in a tech ad).
Held-out adjudication (heldout, heldout2): every disagreement (false positive or false negative) was re-judged blind
by a second annotator who saw the ad and a shuffled candidate list without knowing the source. A confirmed false
positive is stored as a label with adj="added"; a rejected false negative keeps its label with adj="rejected".
Raw metrics ignore both; --adjudicated applies both.

Metrics (micro-averaged over jobs):
  precision    = correct predicted ids / predicted ids
  recall       = correct predicted ids / gold ids in the taxonomy
  recall_open  = correct predicted ids / (gold ids in the taxonomy + OOV gold skills)
  req/nice agreement on correct ids whose gold status is required or nice.
"""
import argparse
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ENGINE)
import skillmatch  # noqa: E402

EVAL_SET = os.path.join(HERE, "eval_set.json")
DEFAULT_DB = os.path.join(ENGINE, "data", "jobs.db")


def load_jobs(db_path, ids):
    if not os.path.exists(db_path):
        return {}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    out = {}
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        q = "SELECT id, title, description_text FROM jobs WHERE id IN (%s)" % ",".join("?" * len(chunk))
        for jid, t, d in con.execute(q, chunk):
            out[jid] = (t, d)
    con.close()
    return out


def new_acc():
    return {"jobs": 0, "tp": 0, "fp": 0, "fn": 0, "oov": 0, "st_ok": 0, "st_n": 0, "y_ok": 0, "y_n": 0}


def score(acc):
    p = acc["tp"] / max(1, acc["tp"] + acc["fp"])
    r = acc["tp"] / max(1, acc["tp"] + acc["fn"])
    ro = acc["tp"] / max(1, acc["tp"] + acc["fn"] + acc["oov"])
    return {"jobs": acc["jobs"], "precision": round(p, 3), "recall": round(r, 3), "recall_open": round(ro, 3),
            "tp": acc["tp"], "fp": acc["fp"], "fn": acc["fn"], "oov": acc["oov"],
            "req_nice_agree": round(acc["st_ok"] / acc["st_n"], 3) if acc["st_n"] else None,
            "years_exact": round(acc["y_ok"] / acc["y_n"], 3) if acc["y_n"] else None}


def evaluate(db_path=DEFAULT_DB, split=None, tax=None, adjudicated=False):
    """{'overall':..., 'by_lang':..., 'by_family':..., 'errors': [...], 'missing': n}"""
    tax = tax or skillmatch.load()
    items = json.load(open(EVAL_SET, encoding="utf-8"))
    if split:
        items = [x for x in items if x["split"] == split]
    jobs = load_jobs(db_path, [x["id"] for x in items])
    overall, by_lang, by_family, errors, missing = new_acc(), {}, {}, [], 0
    for x in items:
        if x["id"] not in jobs:
            missing += 1
            continue
        t, d = jobs[x["id"]]
        res = skillmatch.extract(t, d, tax)
        pred = set(res["skills"])
        labels = [g for g in x["labels"]
                  if (g.get("adj") != "rejected" if adjudicated else g.get("adj") != "added")]
        gold = {g["id"] for g in labels if g["id"] not in ("OOV", "GENERIC")}
        oov = [g["name"] for g in labels if g["id"] == "OOV"]
        gstat = {}
        for g in labels:
            if g["id"] not in ("OOV", "GENERIC"):
                s = "req" if g["status"] == "required" else "nice" if g["status"] == "nice" else "other"
                if s == "req" or gstat.get(g["id"]) is None:
                    gstat[g["id"]] = s
        tp, fp, fn = pred & gold, pred - gold, gold - pred
        st_ok = st_n = 0
        for sid in tp:
            if gstat.get(sid) in ("req", "nice"):
                st_n += 1
                ps = "req" if sid in res["required"] else "nice" if sid in res["nice"] else "other"
                st_ok += ps == gstat[sid]
        y_n = 1 if x.get("years_min") is not None or res["years_min"] is not None else 0
        y_ok = 1 if y_n and x.get("years_min") == res["years_min"] else 0
        for acc in (overall, by_lang.setdefault(x["lang"], new_acc()), by_family.setdefault(x["family"], new_acc())):
            acc["jobs"] += 1
            acc["tp"] += len(tp)
            acc["fp"] += len(fp)
            acc["fn"] += len(fn)
            acc["oov"] += len(oov)
            acc["st_ok"] += st_ok
            acc["st_n"] += st_n
            acc["y_ok"] += y_ok
            acc["y_n"] += y_n
        if fp or fn:
            errors.append({"id": x["id"], "title": x["title"], "lang": x["lang"], "split": x["split"],
                           "fp": sorted(fp), "fn": sorted(fn), "oov": oov,
                           "years": (x.get("years_min"), res["years_min"])})
    return {"overall": score(overall), "by_lang": {k: score(v) for k, v in sorted(by_lang.items())},
            "by_family": {k: score(v) for k, v in sorted(by_family.items())}, "errors": errors, "missing": missing}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--split", choices=["tune", "dev", "dev2", "dev3", "dev4", "dev5", "heldout", "heldout2"])
    ap.add_argument("--errors", action="store_true", help="print per-job false positives / negatives")
    ap.add_argument("--adjudicated", action="store_true",
                    help="held-out with the blind second-annotator adjudication applied (adj=added/rejected)")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    splits = [a.split] if a.split else ["tune", "heldout"]
    for sp in splits:
        r = evaluate(a.db, sp, adjudicated=a.adjudicated)
        print(f"== {sp}: {json.dumps(r['overall'])} (missing jobs: {r['missing']})")
        for k, v in r["by_lang"].items():
            print(f"   lang {k:3} {json.dumps(v)}")
        for k, v in r["by_family"].items():
            print(f"   fam  {k:11} {json.dumps(v)}")
        if a.errors or sp == "tune":
            for e in r["errors"]:
                print(f"   - [{e['lang']}] {e['title'][:60]!r} FP={e['fp']} FN={e['fn']} years={e['years']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
