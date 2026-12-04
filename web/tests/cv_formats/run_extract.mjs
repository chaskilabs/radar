// Format eval harness: run the shipped CV reader (static/cvread.*.js, with the self-hosted pdf.js) on files and build
// the page's default profile (static/skillmatch.*.js profileFromText + areaProfile) from each text.
//   node tests/cv_formats/run_extract.mjs <out.json> [--stream-order | --doc-heuristic] <file>...
// (--stream-order: PDF text in pdf.js order, the old reader; --doc-heuristic: DOC by the text-run fallback only)
// out.json: [{file, kind, code, text, profile, areas}] in argument order. No OCR here (node has no canvas):
// scans and images come back with their error code; tests/cv_formats/browser_eval.mjs measures OCR in a real browser.
import fs from "fs";
import path from "path";
import { createRequire } from "module";
import { pathToFileURL } from "url";

const require = createRequire(import.meta.url);
const WEB = path.resolve(path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1")), "..", "..");
const STATIC = path.join(WEB, "static");
const pick = (dir, re) => path.join(dir, fs.readdirSync(dir).find((f) => re.test(f)));
const CvRead = require(pick(STATIC, /^cvread\.[0-9a-f]{10}\.js$/));
const SM = require(pick(STATIC, /^skillmatch\.[0-9a-f]{10}\.js$/));
const data = JSON.parse(fs.readFileSync(pick(STATIC, /^match\.[0-9a-f]{10}\.json$/), "utf8"));
const tax = SM.load(data), areas = SM.loadAreas(data.areas), cat = SM.skillCatOf(tax);

const args = process.argv.slice(2);
const out = args.shift();
const streamOrder = args[0] === "--stream-order" ? !!args.shift() : false;
const forceHeuristic = args[0] === "--doc-heuristic" ? !!args.shift() : false;
let pdfjs = null;
const env = {
  streamOrder,
  forceHeuristic,
  async pdfjs() {
    if (!pdfjs) {
      const warn = console.warn, log = console.log;
      console.warn = () => {}; console.log = () => {};   // pdf.js complains about @napi-rs/canvas in node
      try { pdfjs = await import(pathToFileURL(pick(path.join(STATIC, "pdfjs"), /^pdf\.min\..*\.mjs$/)).href); }
      finally { console.warn = warn; console.log = log; }
      pdfjs.GlobalWorkerOptions.workerSrc = pathToFileURL(pick(path.join(STATIC, "pdfjs"), /^pdf\.worker\.min\..*\.mjs$/)).href;
    }
    return pdfjs;
  },
};
const res = [];
for (const f of args) {
  const u8 = new Uint8Array(fs.readFileSync(f));
  const r = { file: path.basename(f), kind: CvRead.kindOf(u8, f, ""), code: null, text: "" };
  try {
    const x = await CvRead.extract(u8, path.basename(f), "", env);
    r.kind = x.kind;
    r.text = x.text;
  } catch (e) {
    r.code = e.code || ("error: " + e.message);
  }
  if (r.text) {
    r.profile = SM.profileFromText(tax, r.text);
    r.areas = SM.areaProfile(areas, r.text, r.profile.s, r.profile.n, cat);
  }
  res.push(r);
}
fs.writeFileSync(out, JSON.stringify(res, null, 1));
