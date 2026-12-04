// radar empleos: JavaScript port of engine/skillmatch.py (the docstring there is the spec; this file follows it
// step by step, same names). Deterministic, no network, no AI: plain rules over the compiled taxonomy that
// tools/build_match.py writes to static/match.<hash>.json. Runs in the browser (/para-ti) and in node (parity tests).
// Text is untrusted data: it is only tokenised and looked up in fixed tables (every lookup is a Map, never a
// plain object, so tokens like "constructor" or "__proto__" are just words).
// Offsets are UTF-16 code units here and code points in Python; the only place where that could change a result
// (the "colon in the first 60 characters" header rule) counts code points explicitly, and so do the plural
// fallback and the paraphrase prefix keys.
(function (root) {
  "use strict";
  // Python str.isspace() / re \s (str patterns): this exact set (JS \s differs: no \x1c-\x1f or \x85, adds ﻿)
  const WS = "\\t\\n\\x0b\\x0c\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
  const WS_EDGE = new RegExp("^[" + WS + "]+|[" + WS + "]+$", "g");
  const SEG_SPLIT = new RegExp("(?<=[.;!?])[" + WS + "]+|\\u2022", "gu");
  const TOKEN_RX = /(?<![\p{L}\p{N}])\.?[\p{L}\p{N}]+(?:[.&'’][\p{L}\p{N}]+)*[+#]*/gu;
  // Python (?=[^\W\d_]): word characters minus decimal digits minus "_" = letters plus Nl / No numbers
  const ELISION_RX = /^(?:[ldjnscmt]|qu|dell|all|nell|sull|dall)['’](?=[\p{L}\p{Nl}\p{No}])/iu;
  const ASCII = /^[\x00-\x7f]*$/;
  const SURR = /[\ud800-\udfff]/;
  const FOLD_MAP = new Map([["ß", "ss"], ["ł", "l"], ["ø", "o"], ["æ", "ae"], ["œ", "oe"],
    ["đ", "d"], ["ı", "i"], ["’", "'"]]);
  const FOLD_RX = /[ßłøæœđı’]/g;
  const HARD_BREAK = new Set(",;:()[]{}.!?|•·\"“”<>=*\n");
  const MAX_PENDING_ROUNDS = 3;
  const PLURAL_MIN_LEN = 5;
  const FILLERS = new Set(["or", "more", "plus", "mas", "mais", "oder", "mehr", "ou", "o"]);
  const NUM_RX = /^(\p{Nd}{1,2})\+?$/u;
  const NUM_YRS_RX = /^(\p{Nd}{1,2})\+?(yrs?|years?|anos?|jahre)$/u;
  const ND = /\p{Nd}/u;
  const OK = 1, CTX = 2;

  // ------------------------------------------------------------------ text primitives

  function cpLen(s) { return SURR.test(s) ? Array.from(s).length : s.length; }
  function cpHead(s, n) { return SURR.test(s) ? Array.from(s).slice(0, n).join("") : s.slice(0, n); }
  function pyStrip(s) { return s.replace(WS_EDGE, ""); }
  function stripChars(s, chars, left, right) {
    let a = 0, b = s.length;
    if (left) while (a < b && chars.includes(s[a])) a++;
    if (right) while (b > a && chars.includes(s[b - 1])) b--;
    return s.slice(a, b);
  }
  // int() of a run of Unicode decimal digits (Python accepts any Nd digit). A digit's value is its distance from
  // the start of its run of consecutive Nd code points, modulo 10 (Unicode keeps each 0-9 set contiguous).
  function digitValue(ch) {
    let cp = ch.codePointAt(0);
    if (cp >= 48 && cp <= 57) return cp - 48;
    let start = cp;
    while (start > 0 && ND.test(String.fromCodePoint(start - 1))) start--;
    return (cp - start) % 10;
  }
  function pyInt(s) { let v = 0; for (const ch of s) v = v * 10 + digitValue(ch); return v; }

  function fold(s) {
    s = s.toLowerCase().replace(FOLD_RX, (c) => FOLD_MAP.get(c));
    if (ASCII.test(s)) return s;
    return s.normalize("NFKD").replace(/\p{Mn}/gu, "");
  }

  function tokenize(text) {
    const out = [];
    let prevEnd = 0;
    for (const m of text.matchAll(TOKEN_RX)) {
      let o = m[0], start = m.index;
      const end = start + o.length;
      const el = ELISION_RX.exec(o);
      if (el) {
        o = o.slice(el[0].length);
        start += el[0].length;
      }
      const gap = text.slice(prevEnd, start);
      let brk;
      if (gap.includes("\n")) brk = 2;
      else {
        brk = 0;
        let comma = false;
        for (const c of gap) {
          if (c === ",") comma = true;
          else if (HARD_BREAK.has(c)) { brk = 3; break; }
        }
        if (!brk && comma) brk = 1;
      }
      out.push([ASCII.test(o) ? o.toLowerCase() : fold(o), o, start, end, brk]);
      prevEnd = end;
    }
    return out;
  }

  // ------------------------------------------------------------------ taxonomy

  function trie(data) {
    const rootNode = [new Map(), null];
    const rules = data.rules || [];
    for (const phrase of Object.keys(data.terms)) {
      for (const [item, ri] of data.terms[phrase]) addPhrase(rootNode, phrase, item, ri >= 0 ? rules[ri] : null);
    }
    return rootNode;
  }
  function addPhrase(rootNode, phrase, item, rule) {
    let node = rootNode;
    for (const tok of phrase.split(" ")) {
      let child = node[0].get(tok);
      if (!child) { child = [new Map(), null]; node[0].set(tok, child); }
      node = child;
    }
    if (node[1] === null) node[1] = [];
    node[1].push([item, rule]);
  }
  function phraseIndex(phrases) {
    const idx = new Map();
    for (const ph of phrases) {
      if (!ph.length) continue;
      if (!idx.has(ph[0])) idx.set(ph[0], []);
      idx.get(ph[0]).push(ph);
    }
    return idx;
  }

  function load(d) {
    const tax = { version: d.version, skillItems: d.skills.items, titleItems: d.titles.items };
    tax.skillTrie = trie(d.skills);
    tax.titleTrie = trie(d.titles);
    tax.para = d.skills.para || [];
    tax.paraLit = new Map();
    tax.paraPre = new Map();
    tax.para.forEach(([, slots], pi) => {
      for (const alt of slots[0]) {
        if (alt.endsWith("*")) {
          const k = cpHead(alt, 3);
          if (!tax.paraPre.has(k)) tax.paraPre.set(k, []);
          tax.paraPre.get(k).push([alt.slice(0, -1), pi]);
        } else {
          if (!tax.paraLit.has(alt)) tax.paraLit.set(alt, []);
          tax.paraLit.get(alt).push(pi);
        }
      }
    });
    tax.window = d.window;
    tax.ctx = new Map();
    for (const name of Object.keys(d.ctx)) {
      const g = d.ctx[name];
      tax.ctx.set(name, [new Set(g.words), new Set(g.cats), new Set(g.skills)]);
    }
    tax.senRank = new Map(d.sen.rank.map((lvl, i) => [lvl, i]));
    tax.senTrie = [new Map(), null];
    tax.senItems = [];
    for (const [ph, lvl, rule] of d.sen.terms) {
      tax.senItems.push({ id: lvl });
      addPhrase(tax.senTrie, ph, tax.senItems.length - 1, rule);
    }
    tax.senYears = d.sen.years;
    const y = d.years;
    tax.yearWords = new Set(y.year_words);
    tax.expWords = new Set(y.exp_words);
    tax.minWords = new Set(y.min_words);
    tax.rangeWords = new Set(y.range_words);
    tax.numberWords = new Map(Object.entries(y.number_words));
    tax.yearSkip = y.skip;
    const sec = d.sections;
    tax.headerMax = sec.header_max;
    tax.headers = sec.headers;
    tax.headerIndex = new Map();
    for (const [ph, kind] of tax.headers) {
      const k = ph.join(" ");
      if (ph.length && !tax.headerIndex.has(k)) tax.headerIndex.set(k, kind);
    }
    tax.inline = new Map(Object.entries(sec.inline).map(([k, v]) => [k, phraseIndex(v)]));
    tax.preambleAbout = !!sec.preamble_about;
    tax.eduMaxLines = sec.edu_max_lines;
    tax.aboutPrefixes = sec.about_prefixes;
    const g = d.guards;
    tax.teamWords = new Set(g.team_words);
    tax.teamExempt = new Set(g.team_exempt_cats);
    tax.linkWords = new Set(g.link_words);
    tax.nextVeto = new Set(g.next_veto);
    tax.degreeWords = new Set(g.degree_words);
    tax.degreeWindow = g.degree_window;
    tax.degreeAfter = g.degree_after;
    tax.degreeAfterWindow = g.degree_after_window;
    return tax;
  }

  // ------------------------------------------------------------------ scan

  function has(list, v) { return !!list && list.includes(v); }
  function nonEmpty(list) { return !!list && list.length > 0; }

  function check(rule, toks, i, j) {
    if (!rule) return OK;
    const cs = rule.cs;
    if (nonEmpty(cs) && !cs.includes(toks.slice(i, j).map((t) => t[1]).join(" "))) return 0;
    const nxt = j < toks.length ? toks[j][0] : null;
    const prv = i > 0 ? toks[i - 1][0] : null;
    if (nxt !== null && has(rule.vn, nxt)) return 0;
    if (prv !== null && has(rule.vp, prv)) return 0;
    const on = rule.on, op = rule.op;
    if ((nonEmpty(on) && on.includes(nxt)) || (nonEmpty(op) && op.includes(prv))) return OK;
    if (rule.ctx) return CTX;
    if (nonEmpty(on) || nonEmpty(op)) return 0;
    return OK;
  }

  function resolveEntries(entries, toks, i, j, plural) {
    const pending = [];
    for (const [item, rule] of entries) {
      if (plural && rule && nonEmpty(rule.cs)) continue;
      const st = check(rule, toks, i, j);
      if (st === OK) return [OK, item, null];
      if (st === CTX) pending.push([item, rule]);
    }
    if (pending.length) return [CTX, pending[0][0], pending];
    return null;
  }

  function scan(rootNode, toks, lo = 0, hi = toks.length) {
    const out = [];
    let i = lo;
    while (i < hi) {
      let node = rootNode, j = i, best = null, plural = false;
      while (j < hi) {
        if (j > i && toks[j][4]) break;
        const tok = toks[j][0];
        let child = node[0].get(tok);
        if (child === undefined && tok.endsWith("s") && cpLen(tok) >= PLURAL_MIN_LEN) {
          child = node[0].get(tok.slice(0, -1));
          if (child === undefined && tok.endsWith("es") && cpLen(tok) >= 6) child = node[0].get(tok.slice(0, -2));
          if (child !== undefined) plural = true;
        }
        if (child === undefined) break;
        node = child;
        j += 1;
        if (node[1] && node[1].length) {
          const res = resolveEntries(node[1], toks, i, j, plural);
          if (res !== null) best = [j, res];
        }
      }
      if (best === null) { i += 1; continue; }
      const [jj, [status, item, entries]] = best;
      out.push([i, jj, item, status, entries]);
      i = jj;
    }
    return out;
  }

  function ctxOk(tax, items, group, toks, m, accepted) {
    const [words, cats, ids] = tax.ctx.get(group);
    const w = tax.window, a = m[0], b = m[1];
    for (let k = Math.max(0, a - w); k < Math.min(toks.length, b + w); k++) {
      if ((k < a || k >= b) && words.has(toks[k][0])) return true;
    }
    if (cats.size || ids.size) {
      for (const o of accepted) {
        if (o === m || o[1] <= a - w || o[0] >= b + w) continue;
        const it = items[o[2]];
        if (ids.has(it.id) || cats.has(it.cat)) return true;
      }
    }
    return false;
  }

  function guarded(tax, toks, a, b, cat) {
    const n = toks.length;
    const exempt = tax.teamExempt.has(cat);
    if (!exempt && b < n && !toks[b][4] && (tax.teamWords.has(toks[b][0]) || tax.nextVeto.has(toks[b][0]))) return true;
    if (!exempt && a >= 1 && !toks[a][4]) {
      const p1 = toks[a - 1][0];
      if (tax.teamWords.has(p1)) return true;
      if (a >= 2 && tax.linkWords.has(p1) && !toks[a - 1][4] && tax.teamWords.has(toks[a - 2][0])) return true;
    }
    let k = a - 1;
    while (k >= 0 && k >= a - tax.degreeWindow) {
      if (toks[k + 1][4] >= 2) break;
      if (tax.degreeWords.has(toks[k][0])) return true;
      k -= 1;
    }
    if (tax.degreeAfter.length) {
      let e = b;
      while (e < n && e < b + tax.degreeAfterWindow && toks[e][4] < 2) e += 1;
      const after = toks.slice(b, e).map((t) => t[0]);
      for (const ph of tax.degreeAfter) if (ph.length && contains(after, ph)) return true;
    }
    return false;
  }

  function altEnd(alt, toks, pos, start) {
    for (const w of alt.split(" ")) {
      if (pos >= toks.length || (pos > start && toks[pos][4] > 1)) return null;
      const tok = toks[pos][0];
      if (!(w.endsWith("*") ? tok.startsWith(w.slice(0, -1)) : tok === w)) return null;
      pos += 1;
    }
    return pos;
  }

  function paraMatch(slots, k, toks, pos, start) {
    if (k === slots.length) return pos;
    const slot = slots[k];
    if (slot[0].startsWith("~")) {
      const max = parseInt(slot[0].slice(1), 10);
      for (let g = 0; g <= max; g++) {
        if (g && (pos + g - 1 >= toks.length || toks[pos + g - 1][4] > 1)) break;
        const r = paraMatch(slots, k + 1, toks, pos + g, start);
        if (r !== null) return r;
      }
      return null;
    }
    for (const alt of slot) {
      const e = altEnd(alt, toks, pos, start);
      if (e !== null) {
        const r = paraMatch(slots, k + 1, toks, e, start);
        if (r !== null) return r;
      }
    }
    return null;
  }

  function lastOk(slot, words) {
    for (const alt of slot) {
      const parts = alt.split(" ");
      const w = parts[parts.length - 1];
      if (w.endsWith("*")) {
        const pre = w.slice(0, -1);
        for (const x of words) if (x.startsWith(pre)) return true;
      } else if (words.has(w)) return true;
    }
    return false;
  }

  function paraScan(tax, toks) {
    const out = [];
    if (!tax.para.length) return out;
    const words = new Set(toks.map((t) => t[0]));
    const dead = new Set();
    tax.para.forEach(([, slots], pi) => { if (!lastOk(slots[slots.length - 1], words)) dead.add(pi); });
    for (let i = 0; i < toks.length; i++) {
      const tok = toks[i][0];
      const cands = new Set();
      for (const pi of tax.paraLit.get(tok) || []) if (!dead.has(pi)) cands.add(pi);
      for (const [pre, pi] of tax.paraPre.get(cpHead(tok, 3)) || []) {
        if (!dead.has(pi) && tok.startsWith(pre)) cands.add(pi);
      }
      for (const pi of [...cands].sort((x, y) => x - y)) {
        const [item, slots] = tax.para[pi];
        const j = paraMatch(slots, 0, toks, i, i);
        if (j !== null) out.push([i, j, item]);
      }
    }
    return out;
  }

  function mergePara(tax, toks, acc, guard = true) {
    const para = paraScan(tax, toks);
    if (!para.length) return acc;
    const spans = new Map();
    for (const m of acc) {
      if (!spans.has(m[2])) spans.set(m[2], []);
      spans.get(m[2]).push([m[0], m[1]]);
    }
    const out = acc.slice();
    for (const [a, b, item] of para) {
      if ((spans.get(item) || []).some(([x, y]) => x < b && a < y)) continue;
      if (guard && guarded(tax, toks, a, b, tax.skillItems[item].cat)) continue;
      if (!spans.has(item)) spans.set(item, []);
      spans.get(item).push([a, b]);
      out.push([a, b, item, OK, null]);
    }
    out.sort((x, y) => x[0] - y[0]);
    return out;
  }

  function finalize(tax, items, toks, matches) {
    const accepted = matches.filter((m) => m[3] === OK);
    let pending = matches.filter((m) => m[3] === CTX);
    for (let round = 0; round < MAX_PENDING_ROUNDS; round++) {
      if (!pending.length) break;
      const still = [];
      let changed = false;
      for (const m of pending) {
        let hit = null;
        for (const [item, rule] of m[4]) {
          if (ctxOk(tax, items, rule.ctx, toks, m, accepted)) { hit = item; break; }
        }
        if (hit === null) still.push(m);
        else {
          m[2] = hit;
          m[3] = OK;
          accepted.push(m);
          changed = true;
        }
      }
      pending = still;
      if (!changed) break;
    }
    accepted.sort((x, y) => x[0] - y[0]);
    return accepted;
  }

  // ------------------------------------------------------------------ segments, sections, years, seniority

  function starts(seq, phrase) {
    if (seq.length < phrase.length) return false;
    for (let k = 0; k < phrase.length; k++) if (seq[k] !== phrase[k]) return false;
    return true;
  }
  function equal(a, b) { return a.length === b.length && starts(a, b); }
  function hasAny(seq, idx) {
    for (let k = 0; k < seq.length; k++) {
      for (const ph of idx.get(seq[k]) || []) {
        if (k + ph.length <= seq.length && starts(seq.slice(k, k + ph.length), ph)) return true;
      }
    }
    return false;
  }
  function contains(seq, phrase) {
    const n = phrase.length, first = phrase[0];
    for (let k = 0; k <= seq.length - n; k++) {
      if (seq[k] === first && starts(seq.slice(k, k + n), phrase)) return true;
    }
    return false;
  }

  function headingLike(line, ntok) {
    const st = pyStrip(stripChars(pyStrip(line), "-*•·# ", true, true));
    return ntok > 0 && ntok <= 6 && st.length > 0 && !".,;".includes(st[st.length - 1]);
  }

  function headerKind(tax, line, ltoks, pre) {
    if (pre && pre.length) {
      const kind = tax.headerIndex.get(pre.join(" "));
      if (kind && kind !== "edu") return kind;
    }
    if (ltoks.length > 0 && ltoks.length <= tax.headerMax) {
      const stripped = pyStrip(stripChars(pyStrip(line), "*_ ", false, true));
      for (const [ph, kind] of tax.headers) {
        if (kind === "edu" && !equal(ltoks, ph)) continue;
        if (equal(ltoks, ph) || (ph.length >= 2 && starts(ltoks, ph)) || (stripped.endsWith(":") && starts(ltoks, ph))) return kind;
      }
      if (ltoks.length <= 5 && headingLike(line, ltoks.length)
          && tax.aboutPrefixes.some((ph) => ph.length && starts(ltoks, ph))) return "about";
    }
    return null;
  }

  function* lines(text, toks, bodyStart, k) {
    let pos = bodyStart;
    const n = toks.length;
    for (const line of text.slice(bodyStart).split("\n")) {
      const lineEnd = pos + line.length;
      const k0 = k;
      while (k < n && toks[k][2] < lineEnd) k += 1;
      const colon = line.indexOf(":");
      const colonCp = colon < 0 ? -1 : cpLen(line.slice(0, colon));
      let pre = null;
      if (colonCp > 0 && colonCp <= 60) pre = toks.slice(k0, k).filter((t) => t[2] < pos + colon).map((t) => t[0]);
      yield [line, pos, k0, k, pre];
      pos = lineEnd + 1;
    }
  }

  function hasHeader(tax, text, toks, bodyStart, k) {
    for (const [line, , k0, k1, pre] of lines(text, toks, bodyStart, k)) {
      if (headerKind(tax, line, toks.slice(k0, k1).map((t) => t[0]), pre)) return true;
    }
    return false;
  }

  function segmentStatus(tax, text, toks, bodyStart) {
    const n = toks.length;
    const status = new Array(n).fill("");
    let k = 0;
    while (k < n && toks[k][2] < bodyStart) { status[k] = "req"; k += 1; }
    let section = tax.preambleAbout && hasHeader(tax, text, toks, bodyStart, k) ? "about" : "";
    let eduLeft = 0;
    const inl = tax.inline, about = inl.get("about") || new Map();
    for (const [line, pos, k0, k1, pre] of lines(text, toks, bodyStart, k)) {
      const kind = headerKind(tax, line, toks.slice(k0, k1).map((t) => t[0]), pre);
      if (kind) {
        section = kind;
        eduLeft = tax.eduMaxLines;
      } else if (section === "edu" && k1 > k0) {
        eduLeft -= 1;
        if (eduLeft < 0) section = "";
      } else if ((section === "about" || section === "edu") && headingLike(line, k1 - k0)) {
        section = "";
      }
      const cuts = [];
      for (const mm of line.matchAll(SEG_SPLIT)) cuts.push(mm.index + mm[0].length);
      cuts.push(line.length);
      let kk = k0;
      for (const c of cuts) {
        const segEnd = pos + c;
        const s0 = kk;
        while (kk < k1 && toks[kk][2] < segEnd) kk += 1;
        const stoks = toks.slice(s0, kk).map((t) => t[0]);
        let st = section;
        if (stoks.length) {
          if (hasAny(stoks, inl.get("nice"))) st = "nice";
          else if (hasAny(stoks, inl.get("req"))) st = "req";
          else if (hasAny(stoks, about)) st = "about";
        }
        for (let q = s0; q < kk; q++) status[q] = st;
      }
    }
    return status;
  }

  function num(tax, tok) {
    let m = NUM_RX.exec(tok);
    if (m) return [pyInt(m[1]), false];
    m = NUM_YRS_RX.exec(tok);
    if (m) return [pyInt(m[1]), true];
    const v = tax.numberWords.get(tok);
    return v !== undefined ? [v, false] : [null, false];
  }

  function yearsMentions(tax, toks, status) {
    const out = [];
    const n = toks.length;
    for (let i = 0; i < n; i++) {
      const [v, hasYear] = num(tax, toks[i][0]);
      if (v === null) continue;
      let y = hasYear ? i : null;
      if (y === null) {
        for (const d of [1, 2, 3]) {
          if (i + d >= n) break;
          const t = toks[i + d][0];
          if (tax.yearWords.has(t)) { y = i + d; break; }
          if (!FILLERS.has(t)) break;
        }
      }
      if (y === null) continue;
      let ev = false;
      for (let k = y + 1; k < Math.min(n, y + 7) && !ev; k++) ev = tax.expWords.has(toks[k][0]);
      for (let k = Math.max(0, i - 6); k < i && !ev; k++) ev = tax.expWords.has(toks[k][0]);
      for (let k = Math.max(0, i - 3); k < i && !ev; k++) ev = tax.minWords.has(toks[k][0]);
      if (!ev) continue;
      let lo = v;
      if (i >= 1) {
        const [p] = num(tax, toks[i - 1][0]);
        if (p !== null && p < v) lo = p;
        else if (i >= 2 && tax.rangeWords.has(toks[i - 1][0])) {
          const [p2] = num(tax, toks[i - 2][0]);
          if (p2 !== null && p2 < v) lo = p2;
        }
      }
      let a0 = i, b0 = i;
      while (a0 > 0 && toks[a0][4] === 0 && i - a0 < 25) a0 -= 1;
      while (b0 + 1 < n && toks[b0 + 1][4] === 0 && b0 - i < 25) b0 += 1;
      const seg = toks.slice(a0, b0 + 1).map((t) => t[0]);
      if (tax.yearSkip.some((ph) => ph.length && contains(seg, ph))) continue;
      if (lo >= 0 && lo <= 20) out.push([lo, status[i]]);
    }
    return out;
  }

  function yearsMinOf(mentions) {
    const keep = mentions.filter(([, st]) => st !== "nice" && st !== "about" && st !== "edu").map(([v]) => v);
    if (keep.length) return Math.max(...keep);
    const rest = mentions.filter(([, st]) => st !== "about" && st !== "edu").map(([v]) => v);
    return rest.length ? Math.max(...rest) : null;
  }

  function seniorityOf(tax, titleToks, yearsMin = null) {
    let best = null;
    for (const m of finalize(tax, tax.senItems, titleToks, scan(tax.senTrie, titleToks))) {
      const lvl = tax.senItems[m[2]].id;
      if (best === null || tax.senRank.get(lvl) > tax.senRank.get(best)) best = lvl;
    }
    if (best) return [best, "title"];
    if (yearsMin !== null) {
      const y = tax.senYears;
      return [yearsMin <= y.junior_max ? "junior" : yearsMin <= y.mid_max ? "mid" : "senior", "years"];
    }
    return [null, null];
  }

  // ------------------------------------------------------------------ public API

  function titleIds(tax, toks) {
    const out = [];
    for (const m of finalize(tax, tax.titleItems, toks, scan(tax.titleTrie, toks))) {
      const tid = tax.titleItems[m[2]].id;
      if (!out.includes(tid)) out.push(tid);
    }
    return out;
  }

  // One job ad -> {skills: [[id, count]], required, nice, titles, seniority, seniority_from, years_min}
  // (skills keep Python's dict order: first appearance)
  function extract(tax, title, description, dropAbout = true) {
    title = (title || "").normalize("NFC");
    const body = (description || "").normalize("NFC");
    const text = title + "\n" + body;
    const bodyStart = title.length + 1;
    const toks = tokenize(text);
    let nTitle = 0;
    while (nTitle < toks.length && toks[nTitle][2] < bodyStart) nTitle += 1;
    const status = segmentStatus(tax, text, toks, bodyStart);
    let acc = finalize(tax, tax.skillItems, toks, scan(tax.skillTrie, toks));
    acc = acc.filter((m) => tax.skillItems[m[2]].cat === "idioma"
      || !guarded(tax, toks, m[0], m[1], tax.skillItems[m[2]].cat));
    acc = mergePara(tax, toks, acc);
    const counts = new Map(), seen = new Map();
    for (const [a, , item] of acc) {
      const sid = tax.skillItems[item].id;
      counts.set(sid, (counts.get(sid) || 0) + 1);
      if (!seen.has(sid)) seen.set(sid, new Set());
      seen.get(sid).add(status[a]);
    }
    const skills = [], req = [], nice = [];
    for (const [sid, c] of counts) {
      const sts = seen.get(sid);
      if (dropAbout && [...sts].every((s) => s === "about" || s === "edu")) continue;
      skills.push([sid, c]);
      if (sts.has("req")) req.push(sid);
      else if (sts.has("nice")) nice.push(sid);
    }
    const years = yearsMinOf(yearsMentions(tax, toks, status));
    const titleToks = toks.slice(0, nTitle);
    const [level, src] = seniorityOf(tax, titleToks, years);
    return { skills, required: req, nice, titles: titleIds(tax, titleToks), seniority: level,
      seniority_from: src, years_min: years };
  }

  // A CV (plain text) -> {skills: [[id, count]], languages, titles, seniority, seniority_from, years}
  function extractProfile(tax, text) {
    text = (text || "").normalize("NFC");
    const toks = tokenize(text);
    let acc = finalize(tax, tax.skillItems, toks, scan(tax.skillTrie, toks));
    acc = mergePara(tax, toks, acc, false);
    const counts = new Map();
    for (const [, , item] of acc) {
      const sid = tax.skillItems[item].id;
      counts.set(sid, (counts.get(sid) || 0) + 1);
    }
    const langs = [...counts.keys()].filter((s) => s.startsWith("lang_"));
    const skills = [...counts].filter(([s]) => !s.startsWith("lang_"));
    const titles = [];
    let level = null;
    for (const line of text.split("\n")) {
      const lt = tokenize(line);
      if (lt.length > 0 && lt.length <= 8) {
        const found = finalize(tax, tax.titleItems, lt, scan(tax.titleTrie, lt)).map((m) => tax.titleItems[m[2]].id);
        if (found.length && !titles.length) level = seniorityOf(tax, lt)[0];
        for (const tid of found) if (!titles.includes(tid)) titles.push(tid);
      }
    }
    const years = yearsMinOf(yearsMentions(tax, toks, new Array(toks.length).fill("")));
    let src = level ? "title" : null;
    if (level === null && years !== null) [level, src] = seniorityOf(tax, [], years);
    return { skills, languages: langs, titles, seniority: level, seniority_from: src, years };
  }

  // ------------------------------------------------------------------ profile helpers for /para-ti
  // Not part of the Python port: small, deterministic UI defaults the visitor can always change.

  // The CV's own language (a CV in Spanish means the person reads Spanish even if it never says so).
  const STOP = {
    es: ["el", "la", "los", "las", "del", "y", "con", "una", "anos", "hoy", "espanol", "tambien", "nivel", "clientes",
      "equipo", "ventas", "sobre", "mediante", "actualidad", "habilidades"],
    pt: ["o", "os", "da", "do", "das", "dos", "com", "uma", "nao", "gestao", "atual", "portugues", "tambem", "equipe",
      "vendas", "ao", "na", "no", "em", "habilidades"],
    en: ["the", "and", "of", "with", "for", "in", "to", "years", "present", "english", "team", "customers", "skills",
      "summary", "experience", "native"],
    de: ["und", "der", "die", "das", "mit", "fur", "von", "jahre", "erfahrung", "deutsch", "englisch", "kenntnisse", "im"],
    fr: ["et", "le", "les", "des", "du", "avec", "pour", "ans", "francais", "anglais", "chez", "une", "dans", "au"],
    it: ["il", "di", "della", "per", "anni", "esperienza", "italiano", "inglese", "nel", "gli", "degli"],
    nl: ["het", "van", "met", "voor", "jaar", "ervaring", "nederlands", "engels", "bij", "een"],
  };
  const STOP_SETS = Object.entries(STOP).map(([k, v]) => [k, new Set(v)]);
  function cvLanguage(text) {
    const words = (text || "").toLowerCase().normalize("NFKD").replace(/\p{Mn}/gu, "").match(/\p{L}+/gu) || [];
    let best = null, bestN = 3;
    for (const [code, set] of STOP_SETS) {
      let n = 0;
      for (const w of words) if (set.has(w)) n++;
      if (n > bestN) { best = code; bestN = n; }
    }
    return best;
  }

  // Languages the CV marks as basic ("inglés básico", "Portuguese (basic)", "A2"): left out of the default profile.
  const WEAK = new Set(["basico", "basica", "basic", "elementary", "elemental", "beginner", "principiante",
    "iniciante", "basique", "notions", "grundkenntnisse", "a1", "a2"]);
  function weakLanguages(tax, text) {
    const weak = new Set();
    for (const line of (text || "").normalize("NFC").split("\n")) {
      const lt = tokenize(line);
      if (!lt.some((t) => WEAK.has(t[0]))) continue;
      const ms = scan(tax.skillTrie, lt).filter((m) => tax.skillItems[m[2]].id.startsWith("lang_"));
      ms.forEach((m, k) => {
        const end = Math.min(k + 1 < ms.length ? ms[k + 1][0] : lt.length, m[1] + 4);
        for (let q = m[1]; q < end; q++) {
          if (WEAK.has(lt[q][0])) { weak.add(tax.skillItems[m[2]].id); break; }
        }
      });
    }
    return weak;
  }

  // CV text -> the anonymous profile the page edits and sends: skill ids (most mentioned first, at most 80),
  // title ids, seniority, years, spoken languages (the CV's own language first, basic ones left out).
  function profileFromText(tax, text) {
    const r = extractProfile(tax, text);
    const skills = r.skills.map((x, i) => [x[0], x[1], i]).sort((a, b) => b[1] - a[1] || a[2] - b[2])
      .slice(0, 80).map((x) => x[0]);
    const weak = weakLanguages(tax, text);
    const langs = r.languages.filter((l) => !weak.has(l));
    const own = cvLanguage(text);
    if (own && !langs.includes("lang_" + own) && tax.skillItems.some((it) => it.id === "lang_" + own)) {
      langs.unshift("lang_" + own);
    }
    return { s: skills, t: r.titles.slice(0, 12), n: r.seniority || "", y: r.years, l: langs.slice(0, 12) };
  }


  // ------------------------------------------------------------------ areas: port of engine/areamatch.py
  // Functional area / specialty / level (the docstring of engine/areamatch.py is the spec). Data: the "areas" block
  // of match.json (engine areamatch.compile_data: patterns pre-tokenised, adjacency made symmetric).
  const GENDER_DOT = /(?<=[\p{L}\p{Nl}\p{No}])\.(?:as?|os?)(?![\p{L}\p{N}])/gu;
  const PROFILE_LINES = 3, PROFILE_MAX = 6, PROFILE_LINE_WEIGHTS = [1.0, 0.6, 0.4];

  function patternSet(pats) {
    const lit = new Map(), pre = new Map(), cs = new Map();
    const push = (m, k, v) => { if (!m.has(k)) m.set(k, []); m.get(k).push(v); };
    pats.forEach((p, pi) => {
      const first = p[0][0];
      if (first.startsWith("=")) push(cs, first.slice(1), pi);
      else if (first.endsWith("*")) push(pre, cpHead(first, 3), [first.slice(0, -1), pi]);
      else push(lit, first, pi);
    });
    return { pats, lit, pre, cs };
  }

  function loadAreas(data) {
    const skillCat = new Map();
    return {
      data, version: data.version,
      ps: patternSet(data.patterns), lps: patternSet(data.level_patterns),
      areaRank: new Map(data.areas.map((a, i) => [a.id, i])),
      related: new Map(Object.entries(data.related)),
      skillCats: new Map(Object.entries(data.skill_cats)),
      skillCat,
    };
  }

  function tokOk(spec, tok) {
    if (spec.startsWith("=")) return tok[1] === spec.slice(1);
    const f = tok[0];
    if (spec.endsWith("*")) return f.startsWith(spec.slice(0, -1));
    if (f === spec) return true;
    const n = cpLen(f);
    if (n >= 5 && f.endsWith("s") && f.slice(0, -1) === spec) return true;
    return n >= 6 && f.endsWith("es") && f.slice(0, -2) === spec;
  }

  function areaScan(ps, toks) {
    const out = [], n = toks.length;
    let i = 0;
    while (i < n) {
      const f = toks[i][0], cands = new Set(ps.lit.get(f) || []);
      const fl = cpLen(f);
      if (fl >= 5 && f.endsWith("s")) {
        for (const x of ps.lit.get(f.slice(0, -1)) || []) cands.add(x);
        if (fl >= 6 && f.endsWith("es")) for (const x of ps.lit.get(f.slice(0, -2)) || []) cands.add(x);
      }
      for (const [p, pi] of ps.pre.get(cpHead(f, 3)) || []) if (f.startsWith(p)) cands.add(pi);
      for (const x of ps.cs.get(toks[i][1]) || []) cands.add(x);
      let best = null, bestLen = 0;
      for (const pi of [...cands].sort((a, b) => a - b)) {
        const spec = ps.pats[pi][0], L = spec.length;
        if (L <= bestLen || i + L > n) continue;
        let ok = true;
        for (let k = 0; k < L; k++) {
          const t = toks[i + k];
          if ((k > 0 && t[4] > 0) || !tokOk(spec[k], t)) { ok = false; break; }
        }
        if (ok) { best = pi; bestLen = L; }
      }
      if (best === null) i++;
      else { out.push([i, i + bestLen, best]); i += bestLen; }
    }
    return out;
  }

  function areaTokens(text) { return tokenize((text || "").normalize("NFC").replace(GENDER_DOT, " ")); }
  const areaOf = (t) => t.split(".")[0];

  // st = {scores: Map, first: Map, order, veto}
  function scoreText(at, toks, factor, st, only) {
    for (const [, , pi] of areaScan(at.ps, toks)) {
      const [, target, w, kind] = at.ps.pats[pi];
      if (kind === "veto") { st.veto = true; continue; }
      if (target === null || !w) continue;
      if (only && !only.has(areaOf(target))) continue;
      st.scores.set(target, (st.scores.get(target) || 0) + w * factor);
      const a = areaOf(target);
      if (!st.first.has(a)) st.first.set(a, st.order);
      if (!st.first.has(target)) st.first.set(target, st.order);
      st.order++;
    }
  }

  function decide(at, scores, first, titleTot) {
    if (!scores.size) return [null, null, 0];
    const tot = new Map();
    for (const [t, w] of scores) tot.set(areaOf(t), (tot.get(areaOf(t)) || 0) + w);
    const tt = titleTot || new Map(), BIG = 1 << 30;
    let area = null;
    for (const a of tot.keys()) {
      if (area === null) { area = a; continue; }
      const ka = [-tot.get(a), -(tt.get(a) || 0), first.has(a) ? first.get(a) : BIG, at.areaRank.get(a)];
      const kb = [-tot.get(area), -(tt.get(area) || 0), first.has(area) ? first.get(area) : BIG, at.areaRank.get(area)];
      for (let q = 0; q < 4; q++) { if (ka[q] < kb[q]) { area = a; break; } if (ka[q] > kb[q]) break; }
    }
    if (tot.get(area) <= 0) return [null, null, 0];
    let spec = null;
    for (const [t, w] of scores) {
      if (!t.includes(".") || areaOf(t) !== area || !(w > 0)) continue;
      if (spec === null || w > scores.get(spec) || (w === scores.get(spec)
        && (first.has(t) ? first.get(t) : BIG) < (first.has(spec) ? first.get(spec) : BIG))) spec = t;
    }
    return [area, spec, tot.get(area)];
  }

  function skillCatOf(tax) {
    const m = new Map();
    for (const it of tax.skillItems) m.set(it.id, it.cat || "");
    return m;
  }

  function skillsVote(at, skills, skillCat) {
    const fb = at.data.skill_fallback, targets = [];
    for (const s of skills || []) {
      const t = at.skillCats.get(skillCat.get(s) || "");
      if (t) { targets.push(t); if (targets.length >= fb.top) break; }
    }
    if (!targets.length) return [null, null];
    const votes = new Map(), firstIdx = new Map();
    targets.forEach((t, i) => {
      const a = areaOf(t);
      votes.set(a, (votes.get(a) || 0) + 1);
      if (!firstIdx.has(a)) firstIdx.set(a, i);
    });
    let area = null;
    for (const a of votes.keys()) {
      if (area === null || votes.get(a) > votes.get(area)
        || (votes.get(a) === votes.get(area) && firstIdx.get(a) < firstIdx.get(area))) area = a;
    }
    const n = votes.get(area);
    if (n < fb.min_votes || n < fb.min_share * targets.length) return [null, null];
    const sv = new Map();
    for (const t of targets) if (t.includes(".") && areaOf(t) === area) sv.set(t, (sv.get(t) || 0) + 1);
    let spec = null;
    for (const t of sv.keys()) {
      if (spec === null || sv.get(t) > sv.get(spec)
        || (sv.get(t) === sv.get(spec) && targets.indexOf(t) < targets.indexOf(spec))) spec = t;
    }
    if (spec !== null && (sv.get(spec) < fb.spec_min_votes || sv.get(spec) < fb.spec_min_share * n)) spec = null;
    return [area, spec];
  }

  function levelOf(at, toks) {
    const kinds = new Set(areaScan(at.lps, toks).map((m) => at.lps.pats[m[2]][1]));
    for (const k of at.data.level_order) if (kinds.has(k)) return at.data.level_of_kind[k];
    return null;
  }

  function classifyArea(at, title, department, skills, skillCat) {
    const ttoks = areaTokens(title);
    const st = { scores: new Map(), first: new Map(), order: 0, veto: false };
    scoreText(at, ttoks, 1.0, st, null);
    let src = st.scores.size ? "title" : null, titleTot = null;
    if (department && !st.veto) {
      const had = st.scores.size > 0;
      titleTot = new Map();
      for (const [t, w] of st.scores) titleTot.set(areaOf(t), (titleTot.get(areaOf(t)) || 0) + w);
      scoreText(at, areaTokens(department), at.data.dept_weight, st, had ? new Set(titleTot.keys()) : null);
      if (!had && st.scores.size) src = "dept";
    }
    let [area, spec] = decide(at, st.scores, st.first, department && !st.veto ? titleTot : null);
    if (area === null) {
      src = null;
      if (!st.veto && skills && skills.length) {
        [area, spec] = skillsVote(at, skills, skillCat);
        if (area) src = "skills";
      }
    }
    return { area, spec, level: levelOf(at, ttoks), src };
  }

  // A CV -> {areas: [[target, weight]], level}: several areas with weights, most likely first (areamatch.profile).
  function areaProfile(at, text, skills, seniority, skillCat) {
    text = (text || "").normalize("NFC");
    const acc = new Map(), order = [];
    let level = null, used = 0;
    for (const line of text.split("\n")) {
      const lt = areaTokens(line);
      if (!(lt.length > 0 && lt.length <= 8)) continue;
      const st = { scores: new Map(), first: new Map(), order: 0, veto: false };
      scoreText(at, lt, 1.0, st, null);
      const [area, spec, sc] = decide(at, st.scores, st.first, null);
      if (area === null || sc < 2) continue;
      const w = PROFILE_LINE_WEIGHTS[used];
      if (used === 0) level = levelOf(at, lt);
      const t = spec || area;
      if (!acc.has(t)) order.push(t);
      acc.set(t, (acc.get(t) || 0) + w);
      used++;
      if (used >= PROFILE_LINES) break;
    }
    if (skills && skills.length) {
      const [a, s] = skillsVote(at, skills, skillCat);
      if (a) {
        const t = s || a;
        if (!acc.has(t)) order.push(t);
        acc.set(t, (acc.get(t) || 0) + 0.5);
      }
    }
    if (level === null && seniority) level = at.data.level_from_seniority[seniority] || null;
    if (!acc.size) return { areas: [], level };
    const top = Math.max(...acc.values());
    const items = [...order].sort((x, y) => acc.get(y) - acc.get(x) || order.indexOf(x) - order.indexOf(y)).slice(0, PROFILE_MAX);
    return { areas: items.map((t) => [t, Math.floor(acc.get(t) / top * 100 + 0.5) / 100]), level };
  }

  const api = { load, tokenize, fold, extract, extractProfile, cvLanguage, weakLanguages, profileFromText,
    loadAreas, classifyArea, areaProfile, skillCatOf };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SkillMatch = api;
})(typeof self !== "undefined" ? self : this);
