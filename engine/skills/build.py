"""Build skills.json and titles.json from the curated files + ESCO labels (esco_labels.json).

    python skills/build.py            # writes skills/skills.json, skills/titles.json, prints sizes

Output shape (both files; titles have "family" instead of "cat"):
  {"format": 1, "version": "<12 hex>", "kind": "skills"|"titles", "source": ..., "license": ...,
   "items": [{"id", "cat"|"family", "es", "en", "esco"?}],
   "terms": {"folded phrase": [[item_index, rule_index], ...]},
   "rules": [{"cs": [...], "ctx": "...", "vn": [...], "vp": [...], "on": [...], "op": [...]}]}
rule_index -1 = no rule. Phrases are folded tokens joined by one space (skillmatch.phrase_tokens).
skills.json also has "para": [[item_index, slots]] (paraphrase patterns from curated_para.txt, see skillmatch step
5b) and per item the optional metadata "broad": true and "implies": [ids] from curated_meta.txt (step 5c).

ESCO labels are added as extra plain terms only for items whose curated terms carry no rule (an item with
case/context rules keeps exactly its curated terms), after filtering: parentheses removed, 1-4 tokens,
single-token labels dropped, generic labels in ESCO_STOP dropped, and labels listed in
esco_exclude.txt dropped. A phrase that two items both claim without rules is kept for the first item
(curated beats ESCO) and reported.
"""
import gzip
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from skillmatch import parse_term, phrase_tokens, split_terms  # noqa: E402

SOURCE = ("Curated by Chaski Labs; multilingual labels in part from ESCO (European Skills, Competences, "
          "Qualifications and Occupations), European Commission, https://esco.ec.europa.eu, CC BY 4.0. "
          "Changes: subset selected, labels filtered and merged with hand-written terms.")
LICENSE = "Taxonomy data: CC BY 4.0 (ESCO-derived labels); attribution: 'This service uses the ESCO classification of the European Commission.'"
ESCO_STOP = {"english", "spanish", "german", "french", "portuguese", "italian", "dutch", "management", "sales",
             "support", "service", "services", "marketing", "design", "data", "analysis", "teaching", "nursing care",
             "care", "planning", "development", "research", "programming", "operations", "logistics", "office",
             "computer programming", "ict", "it", "web", "network", "networks", "systems", "system", "software",
             "assistant", "manager", "director", "worker", "technician", "operator", "agent", "consultant",
             "specialist", "officer", "advisor", "adviser", "analyst", "engineer", "developer", "designer",
             "venta", "ventas", "gestion", "diseno", "datos", "vendas", "gestao", "dados", "verkauf", "vertrieb",
             "gestion", "vente", "conception", "donnees", "administracion", "administracao", "verwaltung"}


def read_curated(fname, kind_col):
    items = []
    with open(os.path.join(HERE, fname), encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.rstrip("\n")
            if not line.strip() or line.startswith("#"):
                continue
            p = line.split("|")
            if len(p) != 6:
                raise ValueError(f"{fname}:{n}: expected 6 fields, got {len(p)}")
            iid, group, es, en, terms, hint = (x.strip() for x in p)
            if "—" in es or "—" in en:
                raise ValueError(f"{fname}:{n}: em dash in a label")
            items.append({"id": iid, kind_col: group, "es": es, "en": en, "terms": split_terms(terms), "hint": hint})
    return items


def load_exclude():
    path = os.path.join(HERE, "esco_exclude.txt")
    ex = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    ex.add(" ".join(phrase_tokens(line)))
    return ex


def esco_terms(labels, exclude):
    out = []
    for lang, lst in labels.items():
        for lab in lst:
            for part in ([lab] if "/" not in lab else [x for x in lab.split("/")]):
                part = re.sub(r"\([^)]*\)", " ", part).strip()
                toks = phrase_tokens(part)
                if not toks or len(toks) > 4:
                    continue
                ph = " ".join(toks)
                if len(toks) == 1:  # single ESCO words are too often generic ('coordination', 'transport')
                    continue
                if ph in ESCO_STOP or ph in exclude:
                    continue
                out.append(ph)
    return out


def compile_items(items, kind, kind_col, esco, exclude, report):
    terms, rules, rule_ix = {}, [], {}
    plain_owner = {}
    out_items = []
    passes = ([], [])  # (curated terms, ESCO terms): every curated phrase is placed before any ESCO one
    for idx, it in enumerate(items):
        rec = {"id": it["id"], kind_col: it[kind_col], "es": it["es"], "en": it["en"]}
        e = esco.get(("skill:" if kind == "skills" else "occupation:") + it["id"])
        if e:
            rec["esco"] = e["uri"].rsplit("/", 1)[-1]
        out_items.append(rec)
        parsed = []
        for t in it["terms"]:
            ph, rule = parse_term(t)
            if ph:
                parsed.append((ph, rule))
                passes[0].append((idx, ph, rule))
        if e and not any(r for _, r in parsed):
            known = {ph for ph, _ in parsed}
            for ph in esco_terms(e["labels"], exclude):
                if ph not in known:
                    known.add(ph)
                    passes[1].append((idx, ph, None))
    for src, lst_ in enumerate(passes):
        for idx, ph, rule in lst_:
            if rule is None:
                if ph in plain_owner and plain_owner[ph] != idx:
                    report["conflicts"].append((ph, items[plain_owner[ph]]["id"], items[idx]["id"]))
                    continue
                plain_owner[ph] = idx
                ri = -1
                report["esco_terms"] += src
            else:
                key = json.dumps(rule, sort_keys=True)
                if key not in rule_ix:
                    rule_ix[key] = len(rules)
                    rules.append(rule)
                ri = rule_ix[key]
            lst = terms.setdefault(ph, [])
            if [idx, ri] not in lst:
                lst.append([idx, ri])
    # rule-bearing entries first so an ambiguous phrase tries its specific variants before a plain one
    for ph, lst in terms.items():
        lst.sort(key=lambda e: e[1] < 0)
    return {"format": 1, "kind": kind, "source": SOURCE, "license": LICENSE, "items": out_items,
            "terms": dict(sorted(terms.items())), "rules": rules}


def read_para(items):
    """curated_para.txt: 'id | pattern' ; pattern = space-separated slots, '/' between alternatives, '_' joins
    the words of a multi-word alternative (a hyphen also splits words: 'on-call' = 'on_call'), 'prefix*' = token
    starts with prefix (>= 3 letters, single-word alternatives only), '~N' = skip 0..N tokens (N <= 3)."""
    index = {it["id"]: i for i, it in enumerate(items)}
    out = []
    with open(os.path.join(HERE, "curated_para.txt"), encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            iid, _, pat = (x.strip() for x in line.partition("|"))
            if iid not in index:
                raise ValueError(f"curated_para.txt:{n}: unknown id {iid!r}")
            slots = []
            for raw in pat.split():
                if re.fullmatch(r"~[0-3]", raw):
                    slots.append([raw])
                    continue
                alts = []
                for a in raw.split("/"):
                    star = a.endswith("*")
                    toks = phrase_tokens((a[:-1] if star else a).replace("_", " "))
                    if not toks or (star and (len(toks) != 1 or len(toks[0]) < 3)):
                        raise ValueError(f"curated_para.txt:{n}: bad alternative {a!r}")
                    alts.append(" ".join(toks) + ("*" if star else ""))
                slots.append(alts)
            if not slots or slots[0][0].startswith("~") or slots[-1][0].startswith("~"):
                raise ValueError(f"curated_para.txt:{n}: bad pattern {pat!r}")
            out.append([index[iid], slots])
    return out


def read_meta(items):
    """curated_meta.txt: 'id | flags | implied ids' (flags: 'broad'; implied ids comma-separated)."""
    index = {it["id"]: i for i, it in enumerate(items)}
    with open(os.path.join(HERE, "curated_meta.txt"), encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            p = [x.strip() for x in line.split("|")]
            if len(p) != 3 or p[0] not in index:
                raise ValueError(f"curated_meta.txt:{n}: bad line")
            rec = items[index[p[0]]]
            for fl in filter(None, (x.strip() for x in p[1].split(","))):
                if fl != "broad":
                    raise ValueError(f"curated_meta.txt:{n}: unknown flag {fl!r}")
                rec["broad"] = True
            imp = [x.strip() for x in p[2].split(",") if x.strip()]
            for x in imp:
                if x not in index or x == p[0]:
                    raise ValueError(f"curated_meta.txt:{n}: bad implied id {x!r}")
            if imp:
                rec["implies"] = sorted(set(rec.get("implies", []) + imp))


def finish(data):
    body = json.dumps({k: v for k, v in data.items() if k != "version"}, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    data["version"] = hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def main():
    esco_path = os.path.join(HERE, "esco_labels.json")
    esco = json.load(open(esco_path, encoding="utf-8")) if os.path.exists(esco_path) else {}
    exclude = load_exclude()
    report = {"esco_terms": 0, "conflicts": []}
    skills = (read_curated("curated_tech.txt", "cat") + read_curated("curated_business.txt", "cat")
              + read_curated("curated_extra.txt", "cat"))
    titles = read_curated("curated_titles.txt", "family")
    ids = [s["id"] for s in skills]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"duplicate skill ids: {dup}")
    s_out = compile_items(skills, "skills", "cat", esco, exclude, report)
    s_out["para"] = read_para(skills)
    read_meta(s_out["items"])
    s_conf = list(report["conflicts"])
    report["conflicts"] = []
    t_out = compile_items(titles, "titles", "family", esco, exclude, report)
    sizes = {}
    for name, data in (("skills.json", s_out), ("titles.json", t_out)):
        txt = finish(data)
        with open(os.path.join(HERE, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(txt)
        raw = txt.encode("utf-8")
        sizes[name] = (len(raw), len(gzip.compress(raw, 9)), len(data["items"]), len(data["terms"]))
    rules_raw = open(os.path.join(HERE, "rules.json"), "rb").read()
    sizes["rules.json"] = (len(rules_raw), len(gzip.compress(rules_raw, 9)), 0, 0)
    for k, (raw, gz, ni, nt) in sizes.items():
        print(f"{k}: {raw / 1024:.0f} KB raw, {gz / 1024:.0f} KB gzip, {ni} items, {nt} phrases")
    print(f"paraphrase patterns {len(s_out['para'])}; broad items {sum(1 for i in s_out['items'] if i.get('broad'))}; "
          f"items with implies {sum(1 for i in s_out['items'] if i.get('implies'))}")
    print(f"total gzip {sum(v[1] for v in sizes.values()) / 1024:.0f} KB; ESCO terms added {report['esco_terms']}")
    for label, conf in (("skills", s_conf), ("titles", report["conflicts"])):
        if conf:
            print(f"{label}: {len(conf)} phrase conflicts (kept first owner):")
            for c in conf[:80]:
                print("  ", c)
    return 0


if __name__ == "__main__":
    sys.exit(main())
