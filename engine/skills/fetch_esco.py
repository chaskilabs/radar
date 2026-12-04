"""Link curated concepts to ESCO and pull their multilingual labels from the public ESCO API.

    python skills/fetch_esco.py --raw <dir for raw API responses> [--out skills/esco_labels.json]

Source: ESCO (European Skills, Competences, Qualifications and Occupations), European Commission,
public API https://ec.europa.eu/esco/api (no key, no account). Licence: CC BY 4.0 (EU content on
Europa sites, Commission Decision 2011/833/EU and 2019 CC BY 4.0 decision); see README.md.

For every curated line with an ESCO hint (last column) it searches the API (type skill for the skill
files, occupation for the titles file, language en), keeps the hit whose English preferred label equals
the hint (case-insensitive), then reads that concept and stores its preferred + alternative labels in
en es pt de fr. Raw responses are cached as JSON files in --raw (treated as untrusted data: only parsed
as JSON, never executed). Output: {"skill:<id>" | "occupation:<id>": {"uri", "label_en", "labels": {lang: [..]}}}.
At most 1 request per second; stdlib only.
"""
import argparse
import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request

API = "https://ec.europa.eu/esco/api"
LANGS = ("en", "es", "pt", "de", "fr")
HERE = os.path.dirname(os.path.abspath(__file__))
FILES = (("curated_tech.txt", "skill"), ("curated_business.txt", "skill"), ("curated_extra.txt", "skill"), ("curated_titles.txt", "occupation"))
_last = [0.0]


def get(url, raw_dir):
    key = hashlib.sha1(url.encode()).hexdigest()
    path = os.path.join(raw_dir, key + ".json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    wait = 1.0 - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers={"User-Agent": "JobRadarResearch/0.1", "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read().decode("utf-8"))
            break
        except Exception as e:  # network hiccup: retry twice
            if attempt == 2:
                raise
            time.sleep(3)
    _last[0] = time.time()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return data


def hints():
    for fname, typ in FILES:
        with open(os.path.join(HERE, fname), encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line or line.startswith("#"):
                    continue
                p = line.split("|")
                if len(p) == 6 and p[5].strip():
                    yield p[0], typ, p[5].strip()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--out", default=os.path.join(HERE, "esco_labels.json"))
    a = ap.parse_args(argv)
    os.makedirs(a.raw, exist_ok=True)
    out, missing = {}, []
    for cid, typ, hint in hints():
        q = urllib.parse.urlencode({"text": hint, "type": typ, "language": "en", "limit": 10, "full": "false"})
        res = get(f"{API}/search?{q}", a.raw)
        hit = None
        for r in res.get("_embedded", {}).get("results", []):
            if (r.get("preferredLabel", {}).get("en") or r.get("title") or "").strip().lower() == hint.lower():
                hit = r
                break
        if not hit:
            missing.append((cid, hint))
            continue
        q = urllib.parse.urlencode({"uri": hit["uri"], "language": "en"})
        res = get(f"{API}/resource/{typ}?{q}", a.raw)
        labels = {}
        for lang in LANGS:
            pl = res.get("preferredLabel", {}).get(lang)
            alts = res.get("alternativeLabel", {}).get(lang) or []
            labels[lang] = ([pl] if pl else []) + [x for x in alts if x and x != pl]
        out[f"{typ}:{cid}"] = {"uri": hit["uri"], "type": typ, "label_en": res.get("preferredLabel", {}).get("en"), "labels": labels}
        print(f"{cid}: {hit['uri'].rsplit('/', 1)[-1]} ({sum(len(v) for v in labels.values())} labels)", flush=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"linked {len(out)}, not found {len(missing)}: {missing}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
