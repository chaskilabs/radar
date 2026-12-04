"""Accuracy evaluation of the /para-ti ranking (match.py) on the real local DB, with blind human-style judgements.

    python tests/match_eval/eval_match.py profiles                 # profiles.json from the 8 CVs (node: the page's code)
    python tests/match_eval/eval_match.py run --split tune         # top 10 per CV, P@10 from judgements.json
    python tests/match_eval/eval_match.py run --split all --robust # perturbed profiles (30% skills removed, 3 wrong added)
    python tests/match_eval/eval_match.py run ... --packets DIR    # write blind annotation packets for unjudged pairs
    python tests/match_eval/eval_match.py merge DIR                # merge DIR/*.answers.json into judgements.json

The CVs are engine/tests/skills_eval/cvs/*.txt (synthetic personas); cvs.json gives each one's country ("Postulo
desde") and split. Tuning CVs were used to tune match.WEIGHTS; held-out CVs were only measured.

Profiles are what the page builds from the CV with no edits (tools/skillmatch.src.js profileFromText, run in node):
skills, titles, seniority, years, spoken languages. The ranking runs on the real engine/data/jobs.db with `now`
pinned to EVAL_NOW so a re-run sees the same visible jobs.

Judgements (judgements.json): {cv: {job_id: {"label": "relevant"|"partly"|"not", "why": str}}}, written by blind
annotators who saw the CV text and the job ad (title, company, place, language, description) in a shuffled list,
never our score, rank or explanation. P@10 = (relevant + 0.5 x partly) / 10 over the top 10.

Robustness (--robust): per CV, with a fixed seed, 30% of the profile's skills are removed and 3 skills from
categories the profile does not use are added (a visitor who does not edit a noisy extraction).
"""
import argparse
import glob
import hashlib
import json
import os
import random
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.dirname(os.path.dirname(HERE))
ENGINE = os.path.normpath(os.path.join(WEB, "..", "engine"))
sys.path.insert(0, WEB)
import jobindex as J  # noqa: E402
import match as M  # noqa: E402
import queries as Q  # noqa: E402

CVS_DIR = os.path.join(ENGINE, "tests", "skills_eval", "cvs")
DB = os.path.join(ENGINE, "data", "jobs.db")
CVS = os.path.join(HERE, "cvs.json")
PROFILES = os.path.join(HERE, "profiles.json")
JUDGEMENTS = os.path.join(HERE, "judgements.json")
EVAL_NOW = datetime(2026, 12, 4, 1, 0, 0, tzinfo=timezone.utc)  # local DB: last crawl 2026-12-03T23:56Z
SCORE = {"relevant": 1.0, "partly": 0.5, "not": 0.0}
TOP = 10
DESC_CHARS = 3500


def load_json(p, default):
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def save_json(p, obj):
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")


def build_profiles():
    js = glob.glob(os.path.join(WEB, "static", "skillmatch.*.js"))[0]
    tx = glob.glob(os.path.join(WEB, "static", "match.*.json"))[0]
    cvs = load_json(CVS, {})
    cases = [{"kind": "profile", "text": open(os.path.join(CVS_DIR, name), encoding="utf-8").read()} for name in cvs]
    tmp = os.path.join(HERE, ".cases.tmp.json")
    out = os.path.join(HERE, ".out.tmp.json")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cases, fh, ensure_ascii=False)
    try:
        subprocess.run(["node", os.path.join(WEB, "tests", "match_parity.js"), js, tx, tmp, out], check=True)
        res = load_json(out, [])
    finally:
        for p in (tmp, out):
            if os.path.exists(p):
                os.remove(p)
    profiles = {}
    for name, r in zip(cvs, res):
        r["p"] = cvs[name]["country"]
        profiles[name] = r
    save_json(PROFILES, profiles)
    return profiles


def perturb(taxo, prof, name):
    """30% of the skills removed and 3 unrelated skills added, seeded by the CV name."""
    rnd = random.Random(int(hashlib.sha1(name.encode()).hexdigest()[:8], 16))
    skills = list(prof["s"])
    drop = set(rnd.sample(range(len(skills)), round(len(skills) * 0.3)))
    kept = [s for i, s in enumerate(skills) if i not in drop]
    cats = {taxo.cat[taxo.sid[s]] for s in skills}
    pool = [s for i, s in enumerate(taxo.skill_ids) if not taxo.is_lang[i] and taxo.cat[i] not in cats
            and not taxo.broad[i]]
    added = rnd.sample(sorted(pool), 3)
    return dict(prof, s=kept + added), sorted(drop), added


def to_profile(taxo, d):
    body = json.dumps({k: d[k] for k in ("s", "t", "n", "y", "l", "p") if k in d}).encode()
    return M.parse_profile(body, taxo)


def get_index(cache=None):
    taxo = M.Taxo()
    ix = J.JobIndex(DB, log=lambda m: None, taxo=taxo, cache_path=cache)
    if cache and os.path.isfile(cache):
        os.utime(cache, None)
        if ix.load_cache():
            return taxo, ix
    ix.build(now=EVAL_NOW)
    if cache:
        ix.save_cache(ix.snap)
    return taxo, ix


def run(args):
    cvs = load_json(CVS, {})
    profiles = load_json(PROFILES, None) or build_profiles()
    judg = load_json(JUDGEMENTS, {})
    weights = dict(M.WEIGHTS, **load_json(args.weights, {})) if args.weights else None
    taxo, ix = get_index(args.cache)
    s = ix.snap
    if weights:
        s.match.reweight(weights)
    con = Q.connect_ro(DB)
    names = [n for n in cvs if args.split == "all" or cvs[n]["split"] == args.split]
    report, packets, times = {}, {}, []
    for name in names:
        d = profiles[name]
        note = ""
        if args.robust:
            d, dropped, added = perturb(taxo, d, name)
            note = f"  robust: -{len(dropped)} +{added}"
        prof = to_profile(taxo, d)
        ok = J.JobIndex._ok_combos(s, prof.pais)
        t0 = time.perf_counter()
        total, res = M.rank(s, s.match, prof, ok, now=EVAL_NOW, weights=weights, limit=TOP)
        times.append(time.perf_counter() - t0)
        jd = judg.get(name, {})
        labels = [jd.get(r["id"], {}).get("label") for r in res]
        judged = [x for x in labels if x]
        p10 = sum(SCORE[x] for x in judged) / TOP
        report[name] = {"p10": p10, "judged": len(judged), "n": len(res), "total": total,
                        "top": [[r["id"], round(r["score"], 3), r["label"], lab] for r, lab in zip(res, labels)]}
        print(f"{name:45s} P@10 {p10:.2f}  judged {len(judged)}/{len(res)}  cands {total}  "
              f"{times[-1] * 1000:.0f} ms{note}")
        if args.show:
            rows = {j["id"]: j for j in Q.rows_by_ids(con, [r["id"] for r in res])}
            for r, lab in zip(res, labels):
                j = rows.get(r["id"], {})
                print(f"   {r['score']:.2f} {r['label']:5} {lab or '?':8} {(j.get('title') or '')[:55]:55s} "
                      f"@ {(j.get('company_name') or '')[:18]}")
        miss = [r["id"] for r, lab in zip(res, labels) if not lab]
        if miss:
            packets[name] = miss
    for split in ("tune", "heldout"):
        ps = [report[n]["p10"] for n in report if cvs[n]["split"] == split]
        if ps:
            print(f"{split:8s} mean P@10 {sum(ps) / len(ps):.3f}  min {min(ps):.2f}  (n={len(ps)})")
    ps = [r["p10"] for r in report.values()]
    print(f"overall  mean P@10 {sum(ps) / len(ps):.3f}  min {min(ps):.2f}   ranking ms max {max(times) * 1000:.0f}")
    if args.out:
        save_json(args.out, report)
    if args.packets and packets:
        write_packets(args.packets, con, packets, cvs)
    return report


def write_packets(d, con, packets, cvs):
    """One packet per CV: the CV text and the unjudged jobs, shuffled, with opaque keys. No scores, no order."""
    os.makedirs(d, exist_ok=True)
    for name, ids in packets.items():
        rnd = random.Random(name + "|" + "|".join(sorted(ids)))
        ids = sorted(ids)
        rnd.shuffle(ids)
        jobs, keymap = [], {}
        for k, jid in enumerate(ids, 1):
            r = con.execute("SELECT j.title, j.company_name, j.location_raw, j.workplace, j.description_text, "
                            "q.lang FROM jobs j LEFT JOIN job_quality q ON q.job_id = j.id WHERE j.id = ?",
                            (jid,)).fetchone()
            key = f"J{k:02d}"
            keymap[key] = jid
            jobs.append({"key": key, "title": r[0], "company": r[1], "location": r[2], "workplace": r[3],
                         "ad_language": r[5], "description": (r[4] or "(no description: link-only ad)")[:DESC_CHARS]})
        cv = open(os.path.join(CVS_DIR, name), encoding="utf-8").read()
        base = os.path.join(d, os.path.splitext(name)[0])
        save_json(base + ".packet.json", {"cv_name": name, "cv_text": cv,
                                           "applies_from": cvs[name]["country"], "jobs": jobs})
        save_json(base + ".keys.json", keymap)
        print("packet", base + ".packet.json", len(jobs), "jobs")


def merge(d):
    judg = load_json(JUDGEMENTS, {})
    n = 0
    for ans in sorted(glob.glob(os.path.join(d, "*.answers.json"))):
        base = ans[:-len(".answers.json")]
        keymap = load_json(base + ".keys.json", {})
        pk = load_json(base + ".packet.json", {})
        name = pk["cv_name"]
        for key, v in load_json(ans, {}).items():
            if key in keymap and v.get("label") in SCORE:
                judg.setdefault(name, {})[keymap[key]] = {"label": v["label"], "why": str(v.get("why", ""))[:300]}
                n += 1
    save_json(JUDGEMENTS, judg)
    print("merged", n, "judgements")


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("profiles")
    r = sub.add_parser("run")
    r.add_argument("--split", default="all", choices=("tune", "heldout", "all"))
    r.add_argument("--robust", action="store_true")
    r.add_argument("--weights", help="JSON file with WEIGHTS overrides")
    r.add_argument("--packets", help="write annotation packets for unjudged pairs here")
    r.add_argument("--cache", help="snapshot pickle path (speeds up repeated runs)")
    r.add_argument("--out", help="write the report JSON here")
    r.add_argument("--show", action="store_true")
    m = sub.add_parser("merge")
    m.add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "profiles":
        for k, v in build_profiles().items():
            print(k, v)
    elif a.cmd == "run":
        run(a)
    else:
        merge(a.dir)


if __name__ == "__main__":
    main()
