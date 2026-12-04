// End-to-end format eval in a real browser: the live /para-ti page of a local server (real CSP, real lazy loading,
// pdf.js worker, tesseract.js OCR), driven over the Chrome DevTools Protocol. For every file it sets the file
// input exactly as a visitor's pick would, waits for the page to finish, and records the profile the page saved
// (localStorage), the status message, the time taken, and any console error or CSP violation.
//   node tests/cv_formats/browser_eval.mjs <http://127.0.0.1:PORT> <out.json> <file>...
// A "first+second" argument drops the second file 300 ms after the first: the page must cancel the first one and
// show only the second one's profile.
// Needs Edge or Chrome installed (no download). The server: RADAR_PORT=PORT python server.py
import { spawn } from "child_process";
import fs from "fs";
import os from "os";
import path from "path";

const [, , base, out, ...files] = process.argv;
const BROWSERS = [
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "/usr/bin/google-chrome", "/usr/bin/chromium", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
];
const exe = BROWSERS.find((p) => fs.existsSync(p));
if (!exe) { console.error("no Edge/Chrome found"); process.exit(2); }
const port = 9300 + Math.floor(Math.random() * 500);
const prof = fs.mkdtempSync(path.join(os.tmpdir(), "cvfmt-"));
const br = spawn(exe, ["--headless=new", `--remote-debugging-port=${port}`, `--user-data-dir=${prof}`, "--no-first-run",
  "--disable-extensions", "--disable-gpu", "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let ws, seq = 0;
const pending = new Map(), events = [];
async function connect() {
  for (let k = 0; k < 50; k++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      const page = list.find((t) => t.type === "page");
      if (page) {
        ws = new WebSocket(page.webSocketDebuggerUrl);
        await new Promise((ok, no) => { ws.onopen = ok; ws.onerror = no; });
        ws.onmessage = (m) => {
          const d = JSON.parse(m.data);
          if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); }
          else if (d.method) events.push(d);
        };
        return;
      }
    } catch (e) { /* not up yet */ }
    await sleep(200);
  }
  throw new Error("browser did not start");
}
function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((ok, no) => pending.set(id, (d) => (d.error ? no(new Error(method + ": " + d.error.message)) : ok(d.result))));
}
async function ev(expr) {
  const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
  return r.result.value;
}

await connect();
await send("Runtime.enable");
await send("Log.enable");
await send("Page.enable");
const results = [];
for (const f of files) {
  events.length = 0;
  await send("Page.navigate", { url: base + "/para-ti" });
  for (let k = 0; k < 100; k++) {
    if (await ev("document.readyState === 'complete' && !!document.getElementById('pt-drop') && !document.getElementById('pt-drop').hidden").catch(() => false)) break;
    await sleep(100);
  }
  await ev("localStorage.clear(), true");
  const doc = await send("DOM.getDocument", {});
  const q = await send("DOM.querySelector", { nodeId: doc.root.nodeId, selector: "#pt-file" });
  const t0 = Date.now();
  const [first, second] = f.split("+");
  await send("DOM.setFileInputFiles", { files: [path.resolve(first)], nodeId: q.nodeId });
  if (second) {
    await sleep(300);
    await send("DOM.setFileInputFiles", { files: [path.resolve(second)], nodeId: q.nodeId });
  }
  let saved = null, msg = "", msgs = [];
  while (Date.now() - t0 < 240000) {
    await sleep(250);
    msg = await ev("document.getElementById('pt-msg').textContent");
    if (msg && msgs[msgs.length - 1] !== msg) msgs.push(msg);
    saved = await ev("localStorage.getItem('radar.parati.v1')");
    if (saved) break;
    if (msg && !msg.startsWith("Leyendo") && Date.now() - t0 > 1500) break;
  }
  const secs = (Date.now() - t0) / 1000;
  const errors = events.filter((e) => (e.method === "Log.entryAdded" && e.params.entry.level === "error")
    || (e.method === "Runtime.consoleAPICalled" && e.params.type === "error")
    || e.method === "Runtime.exceptionThrown").map((e) => JSON.stringify(e.params).slice(0, 300));
  const p = saved ? JSON.parse(saved) : null;
  results.push({ file: f.split("+").map((x) => path.basename(x)).join("+"), ocr: /\.(png|jpe?g|webp)$|\.scan\.pdf$/i.test(f), seconds: Math.round(secs * 10) / 10,
    msg, msgs, errors, text: "",
    profile: p ? { s: p.s, t: p.t, n: p.n, y: p.y, l: p.l } : null,
    areas: p ? { areas: p.a.map((x) => [x, 0]), level: p.v || null } : null });
  console.error(`${results[results.length - 1].file}  ${secs.toFixed(1)} s  ${p ? p.s.length + " skills" : msg}${errors.length ? "  ERR " + errors[0] : ""}`);
}
fs.writeFileSync(out, JSON.stringify(results, null, 1));
ws.close();
br.kill();
await sleep(500);
try { fs.rmSync(prof, { recursive: true, force: true }); } catch (e) { /* the browser may still hold it */ }
