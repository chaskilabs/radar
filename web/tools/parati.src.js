// radar empleos /para-ti: read a CV in the browser, build an editable anonymous profile, show the offers that fit.
// Readable source; tools/build_match.py strips comments into static/parati.<hash>.js.
// Privacy: the CV text never leaves this page (no network call carries it, nothing stores it). Only the profile
// (taxonomy ids, area ids, a level, a seniority word, years, languages, country, filters) is sent to POST /api/para-ti and saved in
// localStorage. The server answers escaped HTML; this script only moves those nodes (it never builds HTML from data).
(() => {
  const D = document;
  const drop = D.getElementById("pt-drop");
  if (!drop || drop.dataset.off || !window.fetch || !window.DOMParser || !window.SkillMatch) return;
  const $ = (id) => D.getElementById(id);
  const KEY = "radar.parati.v1";
  const MAX_FILE = 10 * 1024 * 1024;
  const msg = $("pt-msg"), profileEl = $("pt-profile"), resultsEl = $("pt-results"), live = $("anuncio");
  let tax = null, skillIndex = [], titleIndex = [], skillLabel = new Map(), titleLabel = new Map();
  let areaTax = null, skillCat = null, areaLabel = new Map();
  const MAX_AREAS = 6;
  // the level the visitor picks, as the old seniority word the ranking also reads (web/areas.py LEVEL_TO_SENIORITY)
  const LEVEL_TO_SEN = { practicas: "intern", junior: "junior", analista: "mid", senior: "senior", jefatura: "lead",
    gerencia: "head", direccion: "director" };
  let state = null, ctl = null, timer = 0;
  drop.hidden = false;

  function say(text) { msg.textContent = text; }
  // The profile is kept in localStorage for MAX_AGE when "Recordar mi perfil" is checked (the default), otherwise
  // only in sessionStorage, which the browser drops when the tab closes (shared or public computers).
  const MAX_AGE = 30 * 24 * 3600 * 1000;
  const remember = $("pt-remember"), savedNote = $("pt-saved");
  function store(s) {
    try {
      localStorage.removeItem(KEY); sessionStorage.removeItem(KEY);
      if (!s) return;
      const keep = !remember || remember.checked;
      (keep ? localStorage : sessionStorage).setItem(KEY, JSON.stringify({ ...s, savedAt: Date.now() }));
    } catch (e) { /* private mode */ }
  }
  function restore() {
    for (const [box, long] of [[localStorage, true], [sessionStorage, false]]) {
      try {
        const v = JSON.parse(box.getItem(KEY) || "null");
        if (!v || !Array.isArray(v.s)) continue;
        if (long && !(Date.now() - (v.savedAt || 0) < MAX_AGE)) { box.removeItem(KEY); continue; }
        if (remember) remember.checked = long;
        delete v.savedAt;
        return v;
      } catch (e) { /* private mode or bad JSON */ }
    }
    return null;
  }

  // ---------------------------------------------------------------- taxonomy (labels, autocomplete)
  async function loadTax() {
    if (tax) return tax;
    const res = await fetch(drop.dataset.tax, { credentials: "same-origin" });
    if (!res.ok) throw new Error("tax");
    const data = await res.json();
    tax = SkillMatch.load(data);
    if (data.areas) {
      areaTax = SkillMatch.loadAreas(data.areas);
      skillCat = SkillMatch.skillCatOf(tax);
      for (const a of data.areas.areas) {
        areaLabel.set(a.id, a.es);
        for (const sp of a.specs) areaLabel.set(sp.id, a.es + ": " + sp.es);
      }
    }
    const keys = (items, terms) => {
      const k = items.map((it) => new Set([SkillMatch.fold(it.es), SkillMatch.fold(it.en)]));
      for (const phrase of Object.keys(terms)) for (const [item] of terms[phrase]) k[item].add(phrase);
      return k;
    };
    const sk = keys(data.skills.items, data.skills.terms), tk = keys(data.titles.items, data.titles.terms);
    data.skills.items.forEach((it, i) => {
      skillLabel.set(it.id, it.es);
      if (!it.id.startsWith("lang_")) skillIndex.push({ id: it.id, label: it.es, f: SkillMatch.fold(it.es), keys: [...sk[i]] });
    });
    data.titles.items.forEach((it, i) => {
      titleLabel.set(it.id, it.es);
      titleIndex.push({ id: it.id, label: it.es, f: SkillMatch.fold(it.es), keys: [...tk[i]] });
    });
    return tax;
  }

  function suggest(index, q, taken) {
    q = SkillMatch.fold(q).trim();
    if (!q) return [];
    const out = [];
    for (const it of index) {
      if (taken.includes(it.id)) continue;
      let r = 9;
      if (it.f === q || it.keys.includes(q)) r = 0;
      else if (it.f.startsWith(q)) r = 1;
      else if (it.keys.some((k) => k.startsWith(q))) r = 2;
      else if (q.length >= 3 && (it.f.includes(q) || it.keys.some((k) => k.includes(q)))) r = 3;
      if (r < 9) out.push([r, it.label.length, it]);
    }
    return out.sort((a, b) => a[0] - b[0] || a[1] - b[1]).slice(0, 8).map((x) => x[2]);
  }

  // ---------------------------------------------------------------- reading the CV
  // static/cvread.*.js (loaded on the first file) turns the file into text; this part only feeds it the browser
  // pieces: pdf.js, a canvas for scanned pages and photos, and OCR (tesseract.js, self-hosted under /static/ocr/,
  // loaded only when a scan or an image needs it). A newer file cancels the one being read.
  const OCR = drop.dataset.ocr || "";
  const MESSAGES = {
    big: "El archivo pesa más de 10 MB. Expórtalo de nuevo a PDF o pega el texto de tu CV.",
    password: "Tu archivo tiene contraseña. Ábrelo, guárdalo sin contraseña (o expórtalo a PDF) y vuelve a soltarlo.",
    scanned: "Tu PDF es una imagen escaneada y todavía no podemos leer CV escaneados. Exporta tu CV a PDF desde Word o Google Docs, o pega el texto.",
    "ocr-off": "Todavía no podemos leer CV en imagen. Exporta tu CV a PDF desde Word o Google Docs, o pega el texto.",
    "ocr-load": "No pudimos cargar el lector de imágenes. Recarga la página o pega el texto de tu CV.",
    "ocr-failed": "No pudimos reconocer el texto de la imagen. Prueba con una foto más nítida y derecha, o pega el texto.",
    "scanned-empty": "No encontramos texto en tu PDF. Si es un escaneo, prueba con una copia más nítida, o pega el texto.",
    empty: "No encontramos texto en el archivo. Exporta tu CV a PDF desde Word o Google Docs, o pega el texto.",
    pages: "No podemos abrir este archivo de Pages. En Pages, usa Archivo > Exportar a > PDF y suelta ese PDF aquí.",
    "doc-old": "Este .doc es de una versión muy antigua de Word. Ábrelo y guárdalo como PDF o DOCX, o pega el texto.",
    pdf: "No pudimos abrir este PDF; puede estar dañado. Expórtalo de nuevo desde Word o Google Docs, o pega el texto.",
    image: "No pudimos abrir esta imagen. Usa una foto JPG, PNG o WEBP, o exporta tu CV a PDF.",
    nozip: "Tu navegador no puede abrir este formato. Guarda tu CV como PDF o pega el texto.",
    unknown: "No reconocemos este formato. Usa PDF, Word (DOCX o DOC), ODT, RTF, TXT o una foto (JPG, PNG o WEBP), o pega el texto.",
  };
  const BROKEN = "No pudimos leer este archivo; puede estar dañado. Exporta tu CV a PDF desde Word o Google Docs, o pega el texto.";
  let job = 0, tess = null, tessLangs = "", tessBusy = false, onOcr = null;
  const scripts = new Map();
  const failWith = (code) => { const e = new Error(code); e.code = code; throw e; };
  const abs = (p) => new URL(p, location.href).href;

  function loadScript(src) {
    if (!scripts.has(src)) {
      scripts.set(src, new Promise((ok, no) => {
        const s = D.createElement("script");
        s.src = src;
        s.onload = ok;
        s.onerror = () => { scripts.delete(src); s.remove(); no(new Error("script")); };
        D.head.append(s);
      }));
    }
    return scripts.get(src);
  }
  function busy(on) { if (on) drop.setAttribute("aria-busy", "true"); else drop.removeAttribute("aria-busy"); }
  function toPng(canvas) {
    return new Promise((ok, no) => canvas.toBlob((b) => (b ? ok(b) : no(new Error("png"))), "image/png"));
  }
  // A photo or screenshot as a PNG of a size OCR reads well: at most 3000 px on the long side, small screenshots
  // enlarged (EXIF rotation is applied by createImageBitmap).
  async function imageFrom(u8, type) {
    let bmp;
    try { bmp = await createImageBitmap(new Blob([u8], type ? { type } : {})); } catch (e) { failWith("image"); }
    const long = Math.max(bmp.width, bmp.height);
    const k = long > 3000 ? 3000 / long : long < 1400 ? Math.min(2.5, 1400 / long) : 1;
    const c = D.createElement("canvas");
    c.width = Math.max(1, Math.round(bmp.width * k));
    c.height = Math.max(1, Math.round(bmp.height * k));
    const ctx = c.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, c.width, c.height);
    ctx.drawImage(bmp, 0, 0, c.width, c.height);
    if (bmp.close) bmp.close();
    return toPng(c);
  }
  // A scanned PDF page drawn at about 2500 px on the long side (close to 300 dpi for A4).
  async function renderPage(page) {
    const one = page.getViewport({ scale: 1 });
    const vp = page.getViewport({ scale: Math.min(4, 2500 / Math.max(one.width, one.height)) });
    const c = D.createElement("canvas");
    c.width = Math.round(vp.width);
    c.height = Math.round(vp.height);
    const ctx = c.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, c.width, c.height);
    await page.render({ canvasContext: ctx, viewport: vp }).promise;
    return toPng(c);
  }
  async function ocrWorker(langs) {
    await loadScript(OCR + "tesseract.min.js");
    if (!tess) {
      tess = await window.Tesseract.createWorker(langs, 1, { workerPath: abs(OCR + "worker.min.js"),
        corePath: abs(OCR).replace(/\/$/, ""), langPath: abs(OCR).replace(/\/$/, ""), workerBlobURL: false,
        gzip: true, cacheMethod: "none", logger: (m) => onOcr && onOcr(m), errorHandler: () => {} });
      tessLangs = langs;
    } else if (tessLangs !== langs) {
      await tess.reinitialize(langs, 1);
      tessLangs = langs;
    }
    return tess;
  }
  // Spanish and English models first; a text that reads as Portuguese is recognised again with the Portuguese one.
  const PT = /\b(profissional|formacao|graduacao|atuacao|competencias|responsavel|ensino|conhecimentos?|portugues|lingua|ltda|nao|voce|experiencia profissional)\b/g;
  async function ocr(img, onProgress, my) {
    let w;
    onOcr = (m) => {
      if (my !== job) return;
      if (m.status === "recognizing text") onProgress(m.progress || 0);
      else if (/^loading/.test(m.status)) say("Leyendo tu CV… preparando el lector de imágenes (la primera vez tarda un poco más).");
    };
    try { w = await ocrWorker("spa+eng"); } catch (e) { if (my !== job) failWith("cancel"); failWith("ocr-load"); }
    if (my !== job) failWith("cancel");
    tessBusy = true;
    try {
      let text = (await w.recognize(img)).data.text || "";
      if (my !== job) failWith("cancel");
      if (new Set(SkillMatch.fold(text).match(PT) || []).size >= 2) {
        w = await ocrWorker("por+eng");
        text = (await w.recognize(img)).data.text || text;
      }
      return text;
    } catch (e) {
      if (e && e.code) throw e;
      failWith("ocr-failed");
    } finally {
      tessBusy = false;
    }
  }
  function progress(p) {
    if (p.step !== "ocr") return;
    const pct = Math.floor((p.p || 0) * 4) * 25;   // a few steps: the message is read out by screen readers
    const where = p.pages > 1 ? `página ${p.page} de ${p.pages}, ` : "";
    const t = `Leyendo tu CV… reconociendo el texto de la imagen (${where}${pct}%). Puede tardar un minuto.`;
    if (msg.textContent !== t) say(t);
  }

  async function readFile(file) {
    const my = ++job;
    if (tessBusy && tess) { tess.terminate(); tess = null; tessBusy = false; }   // stop the previous file's OCR
    if (file.size > MAX_FILE) return say(MESSAGES.big);
    if (!file.size) return say(MESSAGES.empty);
    busy(true);
    say("Leyendo tu CV…");
    let r;
    try {
      await loadScript(drop.dataset.read);
      const u8 = new Uint8Array(await file.arrayBuffer());
      if (my !== job) return;
      r = await window.CvRead.extract(u8, file.name || "", file.type || "", {
        pdfjs: async () => {
          const m = await import(drop.dataset.pdf);
          m.GlobalWorkerOptions.workerSrc = drop.dataset.worker;
          return m;
        },
        check: () => { if (my !== job) failWith("cancel"); },
        ocr: OCR ? (img, onP) => ocr(img, onP, my) : null,
        renderPage: OCR ? renderPage : null,
        imageFrom: OCR ? imageFrom : null,
      }, (p) => { if (my === job) progress(p); });
    } catch (err) {
      if (my !== job || (err && err.code === "cancel")) return;
      busy(false);
      return say((err && MESSAGES[err.code]) || BROKEN);
    }
    if (my !== job) return;
    busy(false);
    await fromText(r.text);
  }

  // The visitor's country from the CV header ("Lima, Perú"), only as a default they can change.
  function guessCountry(text) {
    const head = SkillMatch.fold(text.split("\n").slice(0, 6).join(" "));
    for (const o of $("pt-pais").options) {
      const n = SkillMatch.fold(o.textContent || "");
      if (o.value && n.length > 3 && new RegExp("(^|[^\\p{L}])" + n.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "($|[^\\p{L}])", "u").test(head)) return o.value;
    }
    return "";
  }

  async function fromText(text) {
    try { await loadTax(); } catch (e) { return say("No pudimos cargar la lista de habilidades. Recarga la página."); }
    const p = SkillMatch.profileFromText(tax, text);
    if (!p.s.length && !p.t.length) return say("No reconocimos habilidades ni cargos en tu CV. Agrégalos abajo a mano.");
    const old = state || {};
    const ap = areaTax ? SkillMatch.areaProfile(areaTax, text, p.s, p.n, skillCat) : { areas: [], level: null };
    state = { s: p.s, t: p.t, n: p.n, y: p.y, l: p.l, p: old.p || guessCountry(text), m: old.m || "", f: "", i: "",
      a: ap.areas.map((x) => x[0]).slice(0, MAX_AREAS), v: ap.level || "" };
    say(`Listo: encontramos ${p.s.length} habilidades. Revísalas abajo; tu CV no se guardó ni se envió.`);
    text = "";
    $("pt-text").value = "";
    render();
    save();
    profileEl.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
  }

  // ---------------------------------------------------------------- profile editor (built with textContent only)
  function chip(label, onRemove, refocus) {
    const li = D.createElement("li"), span = D.createElement("span"), b = D.createElement("button");
    li.className = "chip";
    span.textContent = label;
    b.type = "button";
    b.className = "chip-x";
    b.setAttribute("aria-label", "Quitar " + label);
    b.textContent = "×";
    b.addEventListener("click", () => { onRemove(); render(); save(); $(refocus).focus(); });
    li.append(span, b);
    return li;
  }

  function render() {
    profileEl.hidden = false;
    const sk = $("pt-skills"), ti = $("pt-titles");
    sk.replaceChildren(...state.s.map((id) => chip(skillLabel.get(id) || id, () => { state.s = state.s.filter((x) => x !== id); }, "pt-add-skill")));
    ti.replaceChildren(...state.t.map((id) => chip(titleLabel.get(id) || id, () => { state.t = state.t.filter((x) => x !== id); }, "pt-add-title")));
    $("pt-sk-n").textContent = state.s.length ? `(${state.s.length})` : "";
    $("pt-areas").replaceChildren(...state.a.map((id) => chip(areaLabel.get(id) || id, () => { state.a = state.a.filter((x) => x !== id); }, "pt-add-area")));
    $("pt-pais").value = state.p || "";
    $("pt-nivel").value = state.v || "";
    $("pt-years").value = state.y === null || state.y === undefined ? "" : String(state.y);
    $("pt-mod").value = state.m || "";
    const box = $("pt-langs");
    for (const id of state.l) {  // a language outside the usual seven gets its own checkbox
      if (!box.querySelector(`input[value="${CSS.escape(id)}"]`) && skillLabel.has(id)) {
        const lab = D.createElement("label"), inp = D.createElement("input"), sp = D.createElement("span");
        lab.className = "chk";
        inp.type = "checkbox"; inp.name = "l"; inp.value = id;
        sp.textContent = skillLabel.get(id);
        lab.append(inp, sp);
        box.append(lab);
      }
    }
    for (const inp of box.querySelectorAll("input")) inp.checked = state.l.includes(inp.value);
  }

  function save() {
    store(state);
    clearTimeout(timer);
    timer = setTimeout(() => results(1), 350);
  }

  function combo(input, list, index, field, limit) {
    let items = [], active = -1;
    const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); active = -1; };
    const pick = (it) => {
      if (state[field].length >= limit) { say("Llegaste al máximo de " + limit + "."); return; }
      state[field] = state[field].concat(it.id);
      input.value = "";
      close();
      render();
      save();
      input.focus();
    };
    const mark = () => {
      [...list.children].forEach((li, k) => li.setAttribute("aria-selected", k === active ? "true" : "false"));
      if (active >= 0) input.setAttribute("aria-activedescendant", list.children[active].id);
      else input.removeAttribute("aria-activedescendant");
    };
    input.addEventListener("input", async () => {
      try { await loadTax(); } catch (e) { return; }
      items = suggest(index(), input.value, state[field]);
      list.replaceChildren(...items.map((it, k) => {
        const li = D.createElement("li");
        li.id = list.id + "-" + k;
        li.setAttribute("role", "option");
        li.textContent = it.label;
        li.addEventListener("mousedown", (e) => { e.preventDefault(); pick(it); });
        return li;
      }));
      active = -1;
      list.hidden = !items.length;
      input.setAttribute("aria-expanded", items.length ? "true" : "false");
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" && items.length) { e.preventDefault(); active = (active + 1) % items.length; mark(); }
      else if (e.key === "ArrowUp" && items.length) { e.preventDefault(); active = (active - 1 + items.length) % items.length; mark(); }
      else if (e.key === "Enter" && items.length) { e.preventDefault(); pick(items[Math.max(active, 0)]); }
      else if (e.key === "Escape") close();
    });
    input.addEventListener("blur", () => setTimeout(close, 120));
  }

  // ---------------------------------------------------------------- results (server-rendered fragment)
  async function results(pg) {
    if (!state) return;
    if (ctl) ctl.abort();
    const my = ctl = new AbortController();
    const body = JSON.stringify({ s: state.s.slice(0, 80), t: state.t.slice(0, 12), n: state.n || "",
      y: Number.isInteger(state.y) ? state.y : null, l: state.l.slice(0, 12), p: state.p || "", m: state.m || "",
      f: state.f || "", i: state.i || "", a: state.a.slice(0, MAX_AREAS), v: state.v || "", pg });
    resultsEl.hidden = false;
    resultsEl.setAttribute("aria-busy", "true");
    let res, doc;
    try {
      res = await fetch("/api/para-ti", { method: "POST", headers: { "Content-Type": "application/json" }, body,
        credentials: "same-origin", signal: my.signal });
      doc = new DOMParser().parseFromString(await res.text(), "text/html");
    } catch (err) {
      if (err.name !== "AbortError") { resultsEl.removeAttribute("aria-busy"); say("Sin conexión. Prueba de nuevo en un momento."); }
      return;
    }
    if (my !== ctl) return;
    resultsEl.removeAttribute("aria-busy");
    const sec = doc.querySelector("section.cat");
    if (!res.ok || !sec) {
      const err = doc.querySelector(".pt-error");
      return say(res.status === 429 ? "Demasiadas consultas. Espera un minuto." : (err ? err.textContent : "No pudimos actualizar los resultados."));
    }
    D.adoptNode(sec);
    resultsEl.replaceChildren(...sec.childNodes);
    const head = resultsEl.querySelector(".result-head");
    if (live && head) live.textContent = head.textContent.trim();
    if (pg > 1 || resultsEl._paged) {
      resultsEl._paged = pg > 1;
      if (resultsEl.getBoundingClientRect().top < 0) resultsEl.scrollIntoView({ block: "start" });
    }
  }

  resultsEl.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest("button");
    if (!b || !state) return;
    if (b.dataset.pg) return results(parseInt(b.dataset.pg, 10) || 1);
    if (b.dataset.k) {
      state[b.dataset.k] = b.dataset.v || "";
      if (b.dataset.k === "m") $("pt-mod").value = state.m;
      for (const s of b.parentNode.querySelectorAll("button")) s.setAttribute("aria-pressed", s === b ? "true" : "false");
      store(state);
      results(1);
    }
  });

  // ---------------------------------------------------------------- wiring
  const zone = $("pt-zone");
  $("pt-file").addEventListener("change", (e) => { const f = e.target.files && e.target.files[0]; if (f) readFile(f); e.target.value = ""; });
  for (const ev of ["dragenter", "dragover"]) zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add("over"); });
  for (const ev of ["dragleave", "drop"]) zone.addEventListener(ev, () => zone.classList.remove("over"));
  zone.addEventListener("drop", (e) => { e.preventDefault(); const f = e.dataTransfer && e.dataTransfer.files[0]; if (f) readFile(f); });
  D.addEventListener("dragover", (e) => e.preventDefault());
  D.addEventListener("drop", (e) => { if (!zone.contains(e.target)) e.preventDefault(); });
  $("pt-read").addEventListener("click", () => {
    const t = $("pt-text").value;
    if (t.replace(/\s+/g, "").length < 40) return say("Pega un poco más de texto de tu CV.");
    fromText(t);
  });
  combo($("pt-add-skill"), $("pt-skill-list"), () => skillIndex, "s", 80);
  combo($("pt-add-title"), $("pt-title-list"), () => titleIndex, "t", 12);
  $("pt-pais").addEventListener("change", (e) => { state.p = e.target.value; save(); });
  $("pt-nivel").addEventListener("change", (e) => { state.v = e.target.value; state.n = LEVEL_TO_SEN[state.v] || ""; save(); });
  $("pt-add-area").addEventListener("change", (e) => {
    const v = e.target.value;
    e.target.value = "";
    if (!v || !state || state.a.includes(v)) return;
    if (state.a.length >= MAX_AREAS) { say("Llegaste al máximo de " + MAX_AREAS + "."); return; }
    state.a = state.a.concat(v);
    render();
    save();
  });
  $("pt-mod").addEventListener("change", (e) => { state.m = e.target.value; save(); });
  $("pt-years").addEventListener("input", (e) => {
    const v = e.target.value.trim(), n = parseInt(v, 10);
    state.y = v === "" || isNaN(n) ? null : Math.max(0, Math.min(60, n));
    save();
  });
  $("pt-langs").addEventListener("change", () => {
    state.l = [...$("pt-langs").querySelectorAll("input:checked")].map((x) => x.value);
    save();
  });
  $("pt-clear").addEventListener("click", () => {
    state = null;
    store(null);
    if (ctl) ctl.abort();
    profileEl.hidden = true;
    resultsEl.hidden = true;
    resultsEl.replaceChildren();
    if (savedNote) savedNote.hidden = true;
    say("Borramos tu perfil de este navegador.");
    $("pt-file").focus();
  });
  if (remember) remember.addEventListener("change", () => { if (state) store(state); });
  if (savedNote) {
    $("pt-saved-clear").addEventListener("click", () => $("pt-clear").click());
    $("pt-file").addEventListener("change", () => { savedNote.hidden = true; });
  }

  const saved = restore();
  if (saved) {
    state = { s: [], t: [], n: "", y: null, l: [], p: "", m: "", f: "", i: "", a: [], v: "", ...saved };
    loadTax().then(() => {
      state.s = state.s.filter((id) => skillLabel.has(id) && !id.startsWith("lang_"));
      state.t = state.t.filter((id) => titleLabel.has(id));
      state.l = state.l.filter((id) => skillLabel.has(id) && id.startsWith("lang_"));
      state.a = (Array.isArray(state.a) ? state.a : []).filter((id) => areaLabel.has(id)).slice(0, MAX_AREAS);
      if (!LEVEL_TO_SEN[state.v]) state.v = "";
      render();
      results(1);
      if (savedNote) savedNote.hidden = false; else say("Recuperamos tu perfil guardado en este navegador.");
    }, () => say("No pudimos cargar la lista de habilidades. Recarga la página."));
  } else {
    (window.requestIdleCallback || setTimeout)(() => loadTax().catch(() => {}));
  }
})();
