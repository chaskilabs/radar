"""Score engine/areamatch.py against the hand labels (written before the classifier was run on these rows).

    python engine/tests/area_eval/eval_area.py [tuning|heldout|synonyms] [--show]

Precision = correct / classified (abstaining is never wrong); coverage = classified / rows. Specialty precision counts
rows where a specialty was predicted. Gold format: see labels_tuning.txt. Reads the DB read-only (job skills).
"""
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, ENGINE)
import areamatch  # noqa: E402

DB = os.path.join(ENGINE, "data", "jobs.db")


def read_labels(name):
    out = {}
    with open(os.path.join(HERE, f"labels_{name}.txt"), encoding="utf-8") as fh:
        for line in fh:
            if not line.strip() or line.startswith("#"):
                continue
            i, area, level = line.rstrip("\n").split("\t")
            out[int(i)] = (area.split("|"), level.split("|"))
    return out


def area_ok(pred_area, pred_spec, alts):
    """(area correct, spec correct or None when no specialty was predicted)."""
    if pred_area is None:
        return None, None
    a_ok = any(x != "-" and x.split(".")[0] == pred_area for x in alts)
    if pred_spec is None:
        return a_ok, None
    s_ok = pred_spec in alts or pred_area in alts
    return a_ok, s_ok


def evaluate(name, show=False):
    rows = json.load(open(os.path.join(HERE, name + ".json"), encoding="utf-8"))
    labels = read_labels(name)
    skills = {}
    if os.path.exists(DB):
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        ids = [r.get("id") for r in rows if r.get("id")]
        for jid, sk in con.execute("SELECT job_id, skills FROM job_skills WHERE job_id IN (%s)" % ",".join("?" * len(ids)), ids):
            skills[jid] = json.loads(sk or "[]")
        con.close()
    ar = areamatch.load()
    n = len(labels)
    st = {k: 0 for k in ("a_pred", "a_ok", "s_pred", "s_ok", "l_pred", "l_ok", "a_gold", "l_gold")}
    bad = []
    for i, (aalts, lalts) in sorted(labels.items()):
        r = rows[i]
        c = areamatch.classify(r["title"], r.get("department"), skills.get(r.get("id")), ar=ar)
        if any(x != "-" for x in aalts):
            st["a_gold"] += 1
        if any(x != "-" for x in lalts):
            st["l_gold"] += 1
        a_ok, s_ok = area_ok(c["area"], c["spec"], aalts)
        if a_ok is not None:
            st["a_pred"] += 1
            st["a_ok"] += a_ok
        if s_ok is not None:
            st["s_pred"] += 1
            st["s_ok"] += s_ok
        l_ok = None
        if c["level"] is not None:
            st["l_pred"] += 1
            l_ok = c["level"] in lalts
            st["l_ok"] += l_ok
        if show and (a_ok is False or s_ok is False or l_ok is False):
            bad.append(f"{i:3d} {r['title'][:70]!r} [{r.get('department', '')[:25]}] -> {c['spec'] or c['area']} "
                       f"({c['src']}) / {c['level']}   gold {'|'.join(aalts)} / {'|'.join(lalts)}")
    pct = lambda a, b: f"{100 * a / b:.1f}%" if b else "n/a"
    print(f"{name}: {n} rows")
    print(f"  area       precision {pct(st['a_ok'], st['a_pred'])} ({st['a_ok']}/{st['a_pred']}), coverage {pct(st['a_pred'], n)}"
          f", recall on labelled {pct(st['a_ok'], st['a_gold'])}")
    print(f"  specialty  precision {pct(st['s_ok'], st['s_pred'])} ({st['s_ok']}/{st['s_pred']}), coverage {pct(st['s_pred'], n)}")
    print(f"  level      precision {pct(st['l_ok'], st['l_pred'])} ({st['l_ok']}/{st['l_pred']}), coverage {pct(st['l_pred'], n)}"
          f", recall on labelled {pct(st['l_ok'], st['l_gold'])}")
    for b in bad:
        print("   x", b)
    return st


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    for name in args or ["tuning"]:
        evaluate(name, "--show" in sys.argv)
