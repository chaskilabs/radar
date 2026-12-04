"""/para-ti format eval: does every file format give the same profile as the clean TXT of the same CV?

    python tests/cv_formats/eval_formats.py            # table on stdout, report.json next to this file

For every fixture in files/ (make_fixtures.py), the shipped reader (static/cvread.*.js, pdf.js) extracts the text
in node and the page's own code builds the default profile (run_extract.mjs). Measured against the profile of
<cv>.txt: skill ids precision / recall, title ids equal, seniority, years, languages, areas and level equal.
Reading order: word-sequence similarity with the TXT (difflib ratio over word tokens), for the new layout reader
and for pdf.js stream order (the old reader). browser_results.json (browser_eval.mjs: the live page in Edge or
Chrome, real CSP) gives the OCR rows (scans and images; the page keeps no text, so no order score there) and, for
every other file, a check that the browser built the same profile as node.
"""
import difflib
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.dirname(os.path.dirname(HERE))
FILES = os.path.join(HERE, "files")
NODE = shutil.which("node")


def run(files, stream_order=False, doc_heuristic=False):
    d = tempfile.mkdtemp()
    try:
        out = os.path.join(d, "o.json")
        cmd = [NODE, os.path.join(HERE, "run_extract.mjs"), out] + (["--stream-order"] if stream_order else []) +             (["--doc-heuristic"] if doc_heuristic else []) + files
        subprocess.run(cmd, check=True, timeout=600, cwd=WEB)
        with open(out, encoding="utf-8") as fh:
            return json.load(fh)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def words(t):
    return re.findall(r"\w+", (t or "").lower())


def order_score(ref, got):
    return round(difflib.SequenceMatcher(None, words(ref), words(got), autojunk=False).ratio(), 3)


def compare(ref, r):
    """Metrics of one extraction r against the reference extraction ref (both run_extract rows)."""
    if not r.get("profile"):
        return {"ok": False, "code": r.get("code")}
    a, b = set(ref["profile"]["s"]), set(r["profile"]["s"])
    tp = len(a & b)
    return {
        "ok": True,
        "skill_p": round(tp / len(b), 3) if b else 0.0,
        "skill_r": round(tp / len(a), 3) if a else 1.0,
        "missing": sorted(a - b), "extra": sorted(b - a),
        "titles": set(ref["profile"]["t"]) == set(r["profile"]["t"]),
        "seniority": ref["profile"]["n"] == r["profile"]["n"],
        "years": ref["profile"]["y"] == r["profile"]["y"],
        "langs": set(ref["profile"]["l"]) == set(r["profile"]["l"]),
        "areas": [x[0] for x in ref["areas"]["areas"]] == [x[0] for x in r["areas"]["areas"]],
        "area1": ref["areas"]["areas"][:1] and r["areas"]["areas"][:1]
        and ref["areas"]["areas"][0][0] == r["areas"]["areas"][0][0],
        "level": ref["areas"]["level"] == r["areas"]["level"],
        "order": order_score(ref["text"], r["text"]) if r.get("text") else None,
    }


def fmt_of(name):
    base = name.split(".", 1)[1]
    return {"txt": "TXT utf-8", "utf16.txt": "TXT utf-16", "cp1252.txt": "TXT cp1252", "pdf": "PDF",
            "2col.pdf": "PDF 2 columns", "chrome2col.pdf": "PDF 2 columns (Chromium)",
            "chrome.pdf": "PDF dates right, skill grid (Chromium)",
            "docx": "DOCX", "odt": "ODT", "rtf": "RTF", "doc": "DOC", "html": "HTML",
            "md": "Markdown", "pages": "Pages (preview)", "nopreview.pages": "Pages (no preview)",
            "password.pdf": "PDF password", "scan.pdf": "PDF scanned", "png": "PNG", "jpg": "JPG", "webp": "WEBP",
            "photo.jpg": "JPG phone photo"}.get(base, base)


def evaluate():
    files = sorted(glob.glob(os.path.join(FILES, "*")))
    rows = run(files)
    legacy = {r["file"]: r for r in run([f for f in files if re.search(r"\.(2col|chrome2col|chrome)\.pdf$", f)],
                                        stream_order=True)}
    heur = {r["file"]: r for r in run([f for f in files if f.endswith(".doc")], doc_heuristic=True)}
    ref = {r["file"].split(".")[0]: r for r in rows if r["file"].count(".") == 1 and r["file"].endswith(".txt")}
    ocr_path = os.path.join(HERE, "browser_results.json")
    ocr = {}
    if os.path.exists(ocr_path):
        with open(ocr_path, encoding="utf-8") as fh:
            ocr = {r["file"]: r for r in json.load(fh)}
    report = []
    for r in rows:
        cv = r["file"].split(".")[0]
        b, same = ocr.get(r["file"]), None
        if b and b.get("ocr") and b.get("profile"):
            r = dict(b, ocr=True)
        elif b and r.get("profile") and b.get("profile"):
            same = b["profile"] == {k: r["profile"][k] for k in ("s", "t", "n", "y", "l")}
        elif b:
            same = not b.get("profile") and not r.get("profile")
        m = compare(ref[cv], r)
        m.update(file=r["file"], format=fmt_of(r["file"]), kind=r.get("kind"), code=r.get("code"),
                 ocr=bool(r.get("ocr")), seconds=r.get("seconds"), browser_same=same)
        if r["file"] in heur:
            hm = compare(ref[cv], heur[r["file"]])
            m["heuristic_p"], m["heuristic_r"] = hm.get("skill_p"), hm.get("skill_r")
        if r["file"] in legacy:
            m["order_old"] = order_score(ref[cv]["text"], legacy[r["file"]]["text"])
            lm = compare(ref[cv], legacy[r["file"]])
            m["old_skill_r"], m["old_areas"] = lm.get("skill_r"), lm.get("areas")
        report.append(m)
    return report


def table(report):
    by = {}
    for m in report:
        by.setdefault(m["format"], []).append(m)
    out = ["| Format | files | read | skill P | skill R | titles | level | top area | all areas | langs | order | browser = node | notes |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for f, ms in by.items():
        ok = [m for m in ms if m["ok"]]
        avg = lambda k: f"{sum(m[k] for m in ok) / len(ok):.3f}" if ok and all(m[k] is not None for m in ok) else "-"  # noqa: E731
        bs = [m["browser_same"] for m in ms if m.get("browser_same") is not None]
        same = f"{sum(bs)}/{len(bs)}" if bs else ("(OCR)" if any(m["ocr"] for m in ms) else "-")
        cnt = lambda k: f"{sum(1 for m in ok if m[k])}/{len(ok)}" if ok else "-"  # noqa: E731
        notes = sorted({m["code"] for m in ms if m["code"]})
        if any("order_old" in m for m in ms):
            notes.append("old reader order %.3f, skill R %.3f" % (
                sum(m["order_old"] for m in ms) / len(ms), sum(m["old_skill_r"] or 0 for m in ms) / len(ms)))
        if any("heuristic_r" in m for m in ms):
            notes.append("text-run fallback alone: skill P %.3f, R %.3f" % (
                sum(m["heuristic_p"] or 0 for m in ms) / len(ms), sum(m["heuristic_r"] or 0 for m in ms) / len(ms)))
        if any(m["ocr"] for m in ms):
            secs = [m["seconds"] for m in ms if m.get("seconds")]
            notes.append("OCR in Edge" + (f", {sum(secs) / len(secs):.1f} s per file" if secs else ""))
        out.append(f"| {f} | {len(ms)} | {len(ok)} | {avg('skill_p')} | {avg('skill_r')} | {cnt('titles')} | "
                   f"{cnt('level')} | {cnt('area1')} | {cnt('areas')} | {cnt('langs')} | {avg('order')} | {same} | {'; '.join(notes)} |")
    return "\n".join(out)


if __name__ == "__main__":
    if not NODE:
        sys.exit("node is needed")
    rep = evaluate()
    with open(os.path.join(HERE, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1)
    print(table(rep))
    for m in rep:
        if m["ok"] and (m["missing"] or m["extra"]):
            print(f"  {m['file']}: missing {m['missing']} extra {m['extra']}")
