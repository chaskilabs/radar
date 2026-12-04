"""Build the /para-ti browser assets (run from anywhere; writes into radar/web/static):

    python tools/build_match.py

  static/match.<hash>.json      the skills taxonomy compiled for the browser, from engine/skills/{skills,titles,rules}.json,
                                plus the area rules (engine/skills/areas.json via areamatch.compile_data) under "areas".
                                Everything the extractor needs that Python derives at load time (tokenised header
                                phrases, seniority terms, ...) is computed HERE with engine/skillmatch.py's own
                                functions, so the browser port never re-implements phrase parsing.
  static/skillmatch.<hash>.js   tools/skillmatch.src.js (the JS port of engine/skillmatch.py), comments stripped
  static/parati.<hash>.js       tools/parati.src.js (the page: file handling, OCR glue, profile editor, results)
  static/cvread.<hash>.js       tools/cvread.src.js (CV file -> text: PDF layout, DOCX, ODT, DOC, RTF, HTML, MD, TXT,
                                Pages), loaded by the page only when a file is dropped; comments stripped

Old files with the same prefixes are removed. render.py finds the current names by glob.
"""
import glob
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.dirname(HERE)
STATIC = os.path.join(WEB, "static")
ENGINE = os.path.normpath(os.path.join(WEB, "..", "engine"))
sys.path.insert(0, ENGINE)
import skillmatch  # noqa: E402
import areamatch  # noqa: E402


def compile_taxonomy(tax=None):
    """The browser taxonomy: a JSON-ready dict. Same data as skillmatch.Taxonomy, pre-tokenised."""
    tax = tax or skillmatch.load()
    sk, ti, r = tax.skills, tax.titles, tax.rules

    def item(it, kind):
        out = {"id": it["id"], "es": it.get("es") or it.get("en") or it["id"], "en": it.get("en") or it["id"]}
        if kind == "skill":
            out["cat"] = it.get("cat")
            if it.get("broad"):
                out["broad"] = 1
            if it.get("implies"):
                out["implies"] = list(it["implies"])
        else:
            out["family"] = it.get("family")
        return out

    sen_terms = []
    for lvl, terms in r["seniority"]["terms"].items():  # same order as Taxonomy.__init__
        for t in terms:
            ph, rule = skillmatch.parse_term(t)
            if ph:
                sen_terms.append([ph, lvl, rule])
    y = r["years"]
    sec = r["sections"]
    g = r.get("guards", {})
    return {
        "version": tax.version,
        "skills": {"items": [item(it, "skill") for it in sk["items"]], "terms": sk["terms"],
                   "rules": sk.get("rules", []), "para": sk.get("para", [])},
        "titles": {"items": [item(it, "title") for it in ti["items"]], "terms": ti["terms"],
                   "rules": ti.get("rules", [])},
        "window": tax.window,
        "ctx": {name: {"words": sorted(w), "cats": sorted(c), "skills": sorted(s)}
                for name, (w, c, s) in tax.ctx.items()},
        "sen": {"rank": r["seniority"]["rank"], "years": tax.sen_years, "terms": sen_terms},
        "years": {"year_words": sorted(tax.year_words), "exp_words": sorted(tax.exp_words),
                  "min_words": sorted(tax.min_words), "range_words": sorted(tax.range_words),
                  "number_words": tax.number_words, "skip": tax.year_skip},
        "sections": {"header_max": tax.header_max, "headers": [[ph, kind] for ph, kind in tax.headers],
                     "inline": {k: [skillmatch.phrase_tokens(p) for p in v] for k, v in sec["inline"].items()},
                     "preamble_about": tax.preamble_about, "edu_max_lines": tax.edu_max_lines,
                     "about_prefixes": tax.about_prefixes},
        "guards": {"team_words": sorted(tax.team_words), "team_exempt_cats": sorted(tax.team_exempt),
                   "link_words": sorted(tax.link_words), "next_veto": sorted(tax.next_veto),
                   "degree_words": sorted(tax.degree_words), "degree_window": tax.degree_window,
                   "degree_after": tax.degree_after, "degree_after_window": tax.degree_after_window},
        "areas": areamatch.load().data,  # area / specialty / level rules (engine/skills/areas.json, compiled)
        "_licence": "Skills taxonomy: curated terms + ESCO (European Commission), CC BY 4.0, https://esco.ec.europa.eu",
    }


def strip_js(src):
    """Drop comment lines, trailing ' // ...' comments without quotes, and indentation (newlines kept)."""
    out = []
    for line in src.splitlines():
        t = line.strip()
        if not t or t.startswith("//"):
            continue
        t = re.sub(r"\s+//\s[^\"'`]*$", "", t)
        out.append(t)
    return ("\n".join(out) + "\n").encode("utf-8")


def _write(prefix, ext, data):
    for old in glob.glob(os.path.join(STATIC, f"{prefix}.*.{ext}")):
        os.remove(old)
    name = f"{prefix}.{hashlib.sha256(data).hexdigest()[:10]}.{ext}"
    with open(os.path.join(STATIC, name), "wb") as fh:
        fh.write(data)
    return name, len(data)


def build():
    out = []
    tax = compile_taxonomy()
    data = json.dumps(tax, ensure_ascii=False, separators=(",", ":"), sort_keys=False).encode("utf-8")
    out.append(_write("match", "json", data))
    for prefix in ("skillmatch", "parati", "cvread"):
        src = os.path.join(HERE, prefix + ".src.js")
        if os.path.isfile(src):
            with open(src, encoding="utf-8") as fh:
                out.append(_write(prefix, "js", strip_js(fh.read())))
    return out


if __name__ == "__main__":
    for name, size in build():
        print(f"{name}  {size} bytes")
