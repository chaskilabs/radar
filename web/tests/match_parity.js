// Parity harness for the JS port of engine/skillmatch.py (used by tests/test_match.py).
//   node tests/match_parity.js <static/skillmatch.*.js> <static/match.*.json> <cases.json> <out.json>
// cases.json: [{"kind": "job", "title", "description"} | {"kind": "cv", "text"} | {"kind": "tok", "text"}
//              | {"kind": "fold", "text"} | {"kind": "profile", "text"} | {"kind": "area", "title", "department", "skills"}
//              | {"kind": "areaprofile", "text", "skills", "seniority"}]  (profile: the page's default profile)  ->  out.json: one result per case, same order.
"use strict";
const fs = require("fs");
const [, , jsPath, taxPath, casesPath, outPath] = process.argv;
const SM = require(require("path").resolve(jsPath));
const data = JSON.parse(fs.readFileSync(taxPath, "utf8"));
const tax = SM.load(data);
const areas = SM.loadAreas(data.areas);
const skillCat = SM.skillCatOf(tax);
const cases = JSON.parse(fs.readFileSync(casesPath, "utf8"));
const out = cases.map((c) => {
  if (c.kind === "job") return SM.extract(tax, c.title, c.description);
  if (c.kind === "cv") return SM.extractProfile(tax, c.text);
  if (c.kind === "tok") return SM.tokenize(c.text).map((t) => [t[0], t[1], t[4]]);
  if (c.kind === "fold") return SM.fold(c.text);
  if (c.kind === "profile") return SM.profileFromText(tax, c.text);
  if (c.kind === "area") return SM.classifyArea(areas, c.title, c.department, c.skills, skillCat);
  if (c.kind === "areaprofile") return SM.areaProfile(areas, c.text, c.skills, c.seniority, skillCat);
  return null;
});
fs.writeFileSync(outPath, JSON.stringify(out));
