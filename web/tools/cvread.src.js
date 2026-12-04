// radar empleos /para-ti: turn a CV file into plain text. Runs in the browser (loaded only when a file is dropped)
// and in node (tests/cv_formats/run_extract.mjs, the format eval). No network: every byte comes from the file.
// Readable source; tools/build_match.py strips comments into static/cvread.<hash>.js.
//
// Formats, told apart by their first bytes (the extension only breaks ties between text formats):
//   PDF         pdf.js text items, reading order rebuilt from positions (columns are read one after the other);
//               pages without a text layer go to OCR when the page offers it (env.ocr), else code "scanned".
//   DOCX/DOCM   zip: word/document.xml with text boxes (Choice only, never the Fallback copy), tables, headers,
//               footers, and altChunk parts (HTML or RTF pasted in by CV builders).
//   ODT         zip: content.xml, plus headers/footers from styles.xml.
//   Pages       zip: QuickLook/Preview.pdf when present, else code "pages".
//   DOC         Word 97-2003: a compact CFB (OLE2) reader, the FIB, the piece table (clx), compressed (cp1252)
//               and UTF-16 pieces, field instructions dropped. Code "doc-old" for Word 6/95, "password" if encrypted.
//   RTF         control words, \uN with \ucN, \'hh in the document code page, skipped destinations.
//   HTML / MD   tags and markup stripped; TXT in UTF-8, UTF-16 (BOM or zero pattern) or Windows-1252.
//   Images      JPG, PNG, WEBP, GIF, BMP (and HEIC where the browser decodes it) go to OCR.
// Errors are thrown as Error objects whose .code the page turns into a Spanish message.
(function (root) {
  "use strict";
  const MAX_INFLATE = 40 * 1024 * 1024;   // a zip entry may not inflate past this (zip bombs)
  const MAX_PAGES = 20;                   // PDF pages read
  const MAX_OCR_PAGES = 4;                // scanned PDF pages sent to OCR
  const OCR_MIN_CHARS = 25;               // a PDF page with fewer non-space characters counts as having no text

  function fail(code) { const e = new Error(code); e.code = code; throw e; }
  const nonSpace = (s) => s.replace(/\s+/g, "").length;

  // ---------------------------------------------------------------- bytes and text encodings
  function latin1(u8) {
    let s = "";
    for (let i = 0; i < u8.length; i += 8192) s += String.fromCharCode.apply(null, u8.subarray(i, i + 8192));
    return s;
  }
  function decoder(label) {
    try { return new TextDecoder(label); } catch (e) { return new TextDecoder("windows-1252"); }
  }
  // UTF-8 when the bytes are valid UTF-8, UTF-16 by BOM or by the pattern of zero bytes, else Windows-1252.
  function decodeText(u8) {
    if (u8[0] === 0xef && u8[1] === 0xbb && u8[2] === 0xbf) return new TextDecoder("utf-8").decode(u8.subarray(3));
    if (u8[0] === 0xff && u8[1] === 0xfe) return new TextDecoder("utf-16le").decode(u8.subarray(2));
    if (u8[0] === 0xfe && u8[1] === 0xff) return new TextDecoder("utf-16be").decode(u8.subarray(2));
    const n = Math.min(u8.length, 4096);
    let even = 0, odd = 0;
    for (let i = 0; i < n; i++) if (u8[i] === 0) { if (i % 2) odd++; else even++; }
    if (n >= 4 && odd > n / 6 && even < n / 50) return new TextDecoder("utf-16le").decode(u8);
    if (n >= 4 && even > n / 6 && odd < n / 50) return new TextDecoder("utf-16be").decode(u8);
    try { return new TextDecoder("utf-8", { fatal: true }).decode(u8); }
    catch (e) { return new TextDecoder("windows-1252").decode(u8); }
  }

  // ---------------------------------------------------------------- sniffing
  const TEXT_EXT = new Set(["txt", "text", "csv", "log", ""]);
  function kindOf(u8, name, type) {
    const ext = ((name || "").toLowerCase().match(/\.([a-z0-9]+)$/) || ["", ""])[1];
    const b = (i) => u8[i];
    if (latin1(u8.subarray(0, 1024)).indexOf("%PDF-") >= 0) return "pdf";
    if (b(0) === 0x50 && b(1) === 0x4b && (b(2) === 3 || b(2) === 5) && (b(3) === 4 || b(3) === 6)) return "zip";
    if (b(0) === 0xd0 && b(1) === 0xcf && b(2) === 0x11 && b(3) === 0xe0 && b(4) === 0xa1 && b(5) === 0xb1) return "cfb";
    if (b(0) === 0xff && b(1) === 0xd8 && b(2) === 0xff) return "image";
    if (b(0) === 0x89 && b(1) === 0x50 && b(2) === 0x4e && b(3) === 0x47) return "image";
    const h4 = latin1(u8.subarray(0, 16));
    if (h4.startsWith("RIFF") && h4.slice(8, 12) === "WEBP") return "image";
    if (h4.startsWith("GIF8") || h4.startsWith("BM")) return "image";
    if (h4.slice(4, 8) === "ftyp" && /^(heic|heix|hevc|mif1|msf1|avif)/.test(h4.slice(8, 12))) return "image";
    if (u8.length >= 4 && u8.subarray(0, 64).indexOf(0) >= 0 && !/^\xff\xfe|^\xfe\xff/.test(h4)) {
      const t = decodeText(u8.subarray(0, 64));  // UTF-16 text without BOM has zeros too
      if (/[\x00-\x08\x0e-\x1f]/.test(t.replace(/\x00+$/, ""))) return "unknown";
    }
    const head = decodeText(u8.subarray(0, 2048)).replace(/^\ufeff/, "").trimStart();
    if (/^\{\\rtf/.test(head)) return "rtf";
    if (/^(<\?xml[^>]*>\s*)?(<!--[\s\S]*?-->\s*)*(<!doctype html|<html|<head|<body|<meta|<div|<p[\s>]|<table)/i.test(head)
        || ext === "html" || ext === "htm" || ext === "xhtml") return "html";
    if (ext === "md" || ext === "markdown") return "md";
    if (TEXT_EXT.has(ext) || /^text\//.test(type || "") || ext === "doc" || ext === "rtf") return "txt";
    return "unknown";
  }

  // ---------------------------------------------------------------- zip
  function zipIndex(u8) {
    const v = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
    let eocd = -1;
    for (let i = u8.length - 22; i >= Math.max(0, u8.length - 65557); i--) {
      if (v.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
    }
    if (eocd < 0) fail("zip");
    const map = new Map();
    let p = v.getUint32(eocd + 16, true);
    const count = v.getUint16(eocd + 10, true);
    for (let k = 0; k < count && p + 46 <= u8.length; k++) {
      if (v.getUint32(p, true) !== 0x02014b50) break;
      const flags = v.getUint16(p + 8, true), method = v.getUint16(p + 10, true), csize = v.getUint32(p + 20, true);
      const nl = v.getUint16(p + 28, true), el = v.getUint16(p + 30, true), cl = v.getUint16(p + 32, true);
      const name = new TextDecoder().decode(u8.subarray(p + 46, p + 46 + nl));
      map.set(name, { method, csize, local: v.getUint32(p + 42, true), enc: flags & 1 });
      p += 46 + nl + el + cl;
    }
    return map;
  }
  async function inflateRaw(raw) {
    if (typeof DecompressionStream === "undefined") fail("nozip");
    const reader = new Blob([raw]).stream().pipeThrough(new DecompressionStream("deflate-raw")).getReader();
    const parts = [];
    let total = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.length;
      if (total > MAX_INFLATE) { reader.cancel(); fail("big"); }
      parts.push(value);
    }
    const out = new Uint8Array(total);
    let o = 0;
    for (const part of parts) { out.set(part, o); o += part.length; }
    return out;
  }
  async function zipRead(u8, map, name) {
    const e = map.get(name);
    if (!e) return null;
    if (e.enc) fail("password");
    const v = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
    if (e.local + 30 > u8.length || v.getUint32(e.local, true) !== 0x04034b50) fail("zip");
    const start = e.local + 30 + v.getUint16(e.local + 26, true) + v.getUint16(e.local + 28, true);
    const raw = u8.subarray(start, start + e.csize);
    if (e.method === 0) return raw;
    if (e.method === 8) {
      try { return await inflateRaw(raw); } catch (err) { if (err.code) throw err; fail("zip"); }
    }
    fail("zip");
  }
  async function zipText(u8, map, name) {
    const b = await zipRead(u8, map, name);
    return b ? decodeText(b) : "";
  }

  // ---------------------------------------------------------------- XML / HTML scanning (no DOM: same code in node)
  const LATIN1_NAMES = ("nbsp iexcl cent pound curren yen brvbar sect uml copy ordf laquo not shy reg macr deg plusmn " +
    "sup2 sup3 acute micro para middot cedil sup1 ordm raquo frac14 frac12 frac34 iquest Agrave Aacute Acirc Atilde " +
    "Auml Aring AElig Ccedil Egrave Eacute Ecirc Euml Igrave Iacute Icirc Iuml ETH Ntilde Ograve Oacute Ocirc Otilde " +
    "Ouml times Oslash Ugrave Uacute Ucirc Uuml Yacute THORN szlig agrave aacute acirc atilde auml aring aelig ccedil " +
    "egrave eacute ecirc euml igrave iacute icirc iuml eth ntilde ograve oacute ocirc otilde ouml divide oslash ugrave " +
    "uacute ucirc uuml yacute thorn yuml").split(" ");
  const ENT = new Map([["amp", "&"], ["lt", "<"], ["gt", ">"], ["quot", "\""], ["apos", "'"], ["ndash", "-"],
    ["mdash", "-"], ["lsquo", "'"], ["rsquo", "'"], ["sbquo", "'"], ["ldquo", "\""], ["rdquo", "\""], ["bdquo", "\""],
    ["bull", "•"], ["hellip", "..."], ["euro", "€"], ["trade", "™"], ["OElig", "Œ"], ["oelig", "œ"], ["Scaron", "Š"],
    ["scaron", "š"], ["Yuml", "Ÿ"], ["circ", "^"], ["tilde", "~"], ["ensp", " "], ["emsp", " "], ["thinsp", " "],
    ["zwnj", ""], ["zwj", ""], ["lrm", ""], ["rlm", ""], ["dagger", "†"], ["middot", "·"], ["rarr", "→"], ["larr", "←"]]);
  LATIN1_NAMES.forEach((n, i) => ENT.set(n, String.fromCharCode(160 + i)));
  ENT.set("nbsp", " ");
  ENT.set("shy", "");
  function decodeEntities(s) {
    if (s.indexOf("&") < 0) return s;
    return s.replace(/&(#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[a-zA-Z][a-zA-Z0-9]{1,8});?/g, (m, g) => {
      if (g[0] === "#") {
        const cp = g[1] === "x" || g[1] === "X" ? parseInt(g.slice(2), 16) : parseInt(g.slice(1), 10);
        return cp > 0 && cp <= 0x10ffff && !(cp >= 0xd800 && cp <= 0xdfff) ? String.fromCodePoint(cp) : "";
      }
      return ENT.has(g) ? ENT.get(g) : m;
    });
  }
  // Calls open(local, tagSource, selfClosing), close(local), text(decodedText). Comments, CDATA (as text),
  // processing instructions and doctypes are handled; attribute values may hold '>'.
  function scanTags(s, open, close, text, rawUntil) {
    let i = 0;
    const n = s.length;
    while (i < n) {
      const lt = s.indexOf("<", i);
      if (lt < 0) { text(decodeEntities(s.slice(i))); break; }
      if (lt > i) text(decodeEntities(s.slice(i, lt)));
      if (s.startsWith("<!--", lt)) { const e = s.indexOf("-->", lt + 4); i = e < 0 ? n : e + 3; continue; }
      if (s.startsWith("<![CDATA[", lt)) {
        const e = s.indexOf("]]>", lt + 9);
        text(s.slice(lt + 9, e < 0 ? n : e));
        i = e < 0 ? n : e + 3;
        continue;
      }
      if (s[lt + 1] === "?" || s[lt + 1] === "!") { const e = s.indexOf(">", lt); i = e < 0 ? n : e + 1; continue; }
      let j = lt + 1, q = "";
      for (; j < n; j++) {
        const c = s[j];
        if (q) { if (c === q) q = ""; }
        else if (c === "\"" || c === "'") q = c;
        else if (c === ">") break;
      }
      const tag = s.slice(lt + 1, j);
      i = j + 1;
      const m = /^(\/?)\s*([^\s/>]+)/.exec(tag);
      if (!m) { text(decodeEntities("<" + tag + ">")); continue; }
      const qn = m[2], local = qn.slice(qn.indexOf(":") + 1);
      if (m[1]) { close(local); continue; }
      const self = tag.endsWith("/");
      open(local, tag, self);
      if (rawUntil && !self && rawUntil.has(local.toLowerCase())) {   // HTML script/style: skip to the end tag
        const re = new RegExp("</" + local + "\\s*>", "ig");
        re.lastIndex = i;
        const e = re.exec(s);
        i = e ? e.index + e[0].length : n;
        close(local);
      }
    }
  }
  function attr(tag, name) {
    const m = new RegExp("(?:^|\\s)(?:[\\w-]+:)?" + name + "\\s*=\\s*(\"[^\"]*\"|'[^']*')").exec(tag);
    return m ? decodeEntities(m[1].slice(1, -1)) : null;
  }

  // Lines from a WordprocessingML part (document, header, footer). Text boxes appear twice in modern files: the
  // mc:Choice copy (wps) and the mc:Fallback copy (VML); only Choice is read. Field instructions and deleted text
  // are not text.
  function docxXmlText(xml) {
    const out = [];
    let line = "", skip = 0, inT = false;
    const push = () => { out.push(line); line = ""; };
    scanTags(xml, (n, tag, self) => {
      if (skip) { if (!self) skip++; return; }
      if (n === "Fallback" || n === "instrText" || n === "delText" || n === "delInstrText") { if (!self) skip = 1; return; }
      if (n === "t") inT = !self;
      else if (n === "tab" || n === "ptab") line += "\t";
      else if (n === "br" || n === "cr") push();
      else if (n === "noBreakHyphen") line += "-";
      else if (n === "sym") { const c = attr(tag, "char"); if (c && /^[0-9a-f]{4}$/i.test(c) && parseInt(c, 16) < 0xf000) line += String.fromCharCode(parseInt(c, 16)); }
      else if (n === "txbxContent" && line.trim()) push();
    }, (n) => {
      if (skip) { skip--; return; }
      if (n === "t") inT = false;
      else if (n === "p") push();
      else if (n === "tc") line && push();
    }, (t) => { if (inT && !skip) line += t; });
    if (line) push();
    return out.join("\n");
  }

  async function docxText(u8, map) {
    const names = [...map.keys()];
    const main = names.find((x) => /^word\/document\d*\.xml$/i.test(x)) || null;
    if (!main) return null;
    const parts = (re) => names.filter((x) => re.test(x)).sort((a, b) => a.localeCompare(b, "en", { numeric: true }));
    const seen = new Set(), head = [], foot = [];
    for (const [list, re] of [[head, /^word\/header\d*\.xml$/i], [foot, /^word\/footer\d*\.xml$/i]]) {
      for (const p of parts(re)) {
        const t = docxXmlText(await zipText(u8, map, p)).trim();
        if (t && !seen.has(t)) { seen.add(t); list.push(t); }
      }
    }
    let body = docxXmlText(await zipText(u8, map, main));
    for (const p of parts(/^word\/[^/]+\.(html?|xhtml|rtf|txt)$/i)) {   // altChunk parts
      const b = await zipRead(u8, map, p);
      const k = kindOf(b, p, "");
      body += "\n" + (k === "rtf" ? rtfText(b) : k === "html" ? htmlText(decodeHtmlBytes(b)) : decodeText(b));
    }
    return head.concat([body], foot).join("\n");
  }

  // ODF text: paragraphs and headings are lines, <text:s text:c="n"/> are spaces; tracked deletions, notes and
  // annotations are not text. Headers/footers come from styles.xml (master pages).
  function odfXmlText(xml, onlyMaster) {
    const out = [];
    let line = "", skip = 0, master = 0;
    const push = () => { out.push(line); line = ""; };
    const SKIP = new Set(["tracked-changes", "annotation", "note", "notes-configuration", "title", "desc",
      "sequence-decls", "variable-decls", "user-field-decls", "bibliography-source", "index-title-template"]);
    scanTags(xml, (n, tag, self) => {
      if (skip) { if (!self) skip++; return; }
      if (SKIP.has(n)) { if (!self) skip = 1; return; }
      if (n === "master-styles" && !self) master++;
      if (onlyMaster && !master) return;
      if (n === "s") line += " ".repeat(Math.min(50, parseInt(attr(tag, "c") || "1", 10) || 1));
      else if (n === "tab") line += "\t";
      else if (n === "line-break") push();
      else if ((n === "frame" || n === "text-box") && line.trim()) push();
    }, (n) => {
      if (skip) { skip--; return; }
      if (n === "master-styles") master--;
      if (onlyMaster && !master) return;
      if (n === "p" || n === "h") push();
    }, (t) => { if (!skip && (!onlyMaster || master)) line += t.replace(/[\r\n\t]+/g, " "); });
    if (line) push();
    return out.join("\n");
  }

  async function odtText(u8, map) {
    if (!map.has("content.xml")) return null;
    const hf = map.has("styles.xml") ? odfXmlText(await zipText(u8, map, "styles.xml"), true).trim() : "";
    return (hf ? hf + "\n" : "") + odfXmlText(await zipText(u8, map, "content.xml"), false);
  }

  // ---------------------------------------------------------------- HTML and Markdown
  const BLOCK = new Set(["p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
    "header", "footer", "ul", "ol", "table", "dt", "dd", "dl", "blockquote", "pre", "hr", "address", "main", "aside",
    "nav", "figure", "figcaption", "form", "fieldset", "legend", "caption", "tbody", "thead", "tfoot", "center", "body"]);
  const RAW = new Set(["script", "style", "template", "noscript", "textarea", "title", "svg", "math", "object", "iframe", "head"]);
  function decodeHtmlBytes(u8) {
    if ((u8[0] === 0xff && u8[1] === 0xfe) || (u8[0] === 0xfe && u8[1] === 0xff) || (u8[0] === 0xef && u8[1] === 0xbb)) return decodeText(u8);
    try { return new TextDecoder("utf-8", { fatal: true }).decode(u8); } catch (e) { /* not UTF-8 */ }
    const m = /<meta[^>]+charset\s*=\s*["']?([\w-]+)/i.exec(latin1(u8.subarray(0, 4096)));
    return decoder(m ? m[1].toLowerCase() : "windows-1252").decode(u8);
  }
  function htmlText(s) {
    const out = [];
    let line = "", pre = 0, skip = 0;
    const push = () => { out.push(line.replace(/[ \u00a0]+/g, " ").trim()); line = ""; };
    scanTags(s, (n, tag, self) => {
      n = n.toLowerCase();
      if (skip && n === "body") skip = 0;   // a head that never closed
      if (skip) { if (!self && RAW.has(n)) skip++; return; }
      if (RAW.has(n) && !self) { if (n === "head" || n === "svg" || n === "math" || n === "object") skip = 1; return; }
      if (n === "pre") pre++;
      if (n === "td" || n === "th") { if (line.trim()) line += "\t"; return; }
      if (n === "img") { return; }
      if (BLOCK.has(n)) { if (line.trim()) push(); if (n === "li") line = "- "; }
    }, (n) => {
      n = n.toLowerCase();
      if (skip) { if (RAW.has(n)) skip--; return; }
      if (n === "pre") pre = Math.max(0, pre - 1);
      if (BLOCK.has(n) && line.trim() && line !== "- ") push();
    }, (t) => {
      if (skip) return;
      if (pre) {
        const parts = t.split(/\r?\n/);
        parts.forEach((x, k) => { if (k) push(); line += x; });
      } else line += t.replace(/[\s]+/g, " ");
    }, new Set(["script", "style", "template", "textarea", "title", "noscript"]));
    if (line.trim()) push();
    return out.join("\n").replace(/\n{3,}/g, "\n\n");
  }
  function mdText(s) {
    const out = [];
    let fence = false;
    for (let ln of s.replace(/\r\n?/g, "\n").split("\n")) {
      if (/^\s*(```|~~~)/.test(ln)) { fence = !fence; continue; }
      if (fence) { out.push(ln); continue; }
      if (/^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(ln)) continue;   // table rule
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(ln)) { out.push(""); continue; }     // horizontal rule
      if (/^\s*(=+|-+)\s*$/.test(ln) && out.length && out[out.length - 1].trim()) continue;   // setext underline
      ln = ln.replace(/^\s{0,3}#{1,6}\s+/, "").replace(/\s+#+\s*$/, "")
        .replace(/^(\s*>)+\s?/, "")
        .replace(/^(\s*)[*+]\s+/, "$1- ")
        .replace(/!\[([^\]]*)\]\([^)]*\)/g, "")
        .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
        .replace(/\[([^\]]+)\]\[[^\]]*\]/g, "$1")
        .replace(/<(https?:\/\/[^>\s]+|[^@>\s]+@[^>\s]+)>/g, "$1")
        .replace(/(\*\*|__)(?=\S)([\s\S]*?\S)\1/g, "$2")
        .replace(/(^|[^\w*])\*(?=\S)([^*]*?\S)\*(?!\w)/g, "$1$2")
        .replace(/(^|[^\w])_(?=\S)([^_]*?\S)_(?!\w)/g, "$1$2")
        .replace(/~~(.+?)~~/g, "$1")
        .replace(/`([^`]+)`/g, "$1")
        .replace(/\\([\\`*_{}[\]()#+\-.!|])/g, "$1");
      if (/^\s*\|.*\|\s*$/.test(ln)) ln = ln.trim().slice(1, -1).split("|").map((c) => c.trim()).join("\t");
      if (/<\/?[a-z][^>]*>/i.test(ln)) ln = htmlText(ln).replace(/\n/g, " ");
      else ln = decodeEntities(ln);
      out.push(ln);
    }
    return out.join("\n");
  }

  // ---------------------------------------------------------------- RTF
  const RTF_SKIP = new Set(["fonttbl", "colortbl", "stylesheet", "info", "pict", "themedata", "colorschememapping",
    "latentstyles", "datastore", "xmlnstbl", "listtable", "listoverridetable", "rsidtbl", "generator", "mmathPr",
    "revtbl", "filetbl", "pgdsctbl", "sp", "picprop", "shppict", "nonshppict", "objdata", "objclass", "fldinst",
    "bkmkstart", "bkmkend", "xe", "tc", "txe", "docvar", "userprops", "falt", "panose", "listpicture", "atnid",
    "atnauthor", "annotation", "atrfstart", "atrfend", "wgrffmtfilter", "defchp", "defpap", "pn", "pntext", "pntxta",
    "pntxtb", "bliptag", "blipuid", "fchars", "lchars", "protusertbl", "ftnsep", "ftnsepc", "ftncn", "aftnsep",
    "aftnsepc", "aftncn", "template", "operator", "author", "title", "subject", "keywords", "comment", "doccomm",
    "hlinkbase", "passwordhash", "password", "ud", "upr"]);
  const RTF_KEEP_STARRED = new Set(["shpinst", "shptxt", "fldrslt", "result", "ud", "upr"]);
  const RTF_CHAR = { emdash: "-", endash: "-", bullet: "•", lquote: "'", rquote: "'", ldblquote: "\"",
    rdblquote: "\"", emspace: " ", enspace: " ", qmspace: " ", zwj: "", zwnj: "", ltrmark: "", rtlmark: "" };
  function rtfText(u8) {
    const s = latin1(u8);
    const n = s.length;
    const out = [];
    let cp = 1252, dec = decoder("windows-1252"), bytes = [];
    let st = { skip: false, uc: 1, fresh: true, star: false };
    const stack = [];
    let ucSkip = 0;
    const flush = () => { if (bytes.length) { out.push(dec.decode(new Uint8Array(bytes))); bytes = []; } };
    const emit = (t) => { if (!st.skip) { flush(); out.push(t); } };
    let i = 0;
    while (i < n) {
      const c = s[i];
      if (st.skip && c !== "{" && c !== "}" && c !== "\\") {   // inside a skipped group (pictures): jump ahead
        let j = i + 1;
        while (j < n && s[j] !== "{" && s[j] !== "}" && s[j] !== "\\") j++;
        i = j;
        continue;
      }
      if (c === "{") {
        flush(); stack.push(st); st = { skip: st.skip, uc: st.uc, fresh: true, star: false }; ucSkip = 0; i++;
        if (stack.length > 400) fail("rtf");
        continue;
      }
      if (c === "}") { flush(); st = stack.pop() || st; ucSkip = 0; i++; continue; }
      if (c === "\\") {
        const d = s[i + 1];
        if (d === undefined) break;
        if (/[a-zA-Z]/.test(d)) {
          let j = i + 1;
          while (j < n && j - i < 33 && /[a-zA-Z]/.test(s[j])) j++;
          const word = s.slice(i + 1, j);
          let param = null;
          const m = /^-?\d{1,10}/.exec(s.slice(j, j + 11));
          if (m) { param = parseInt(m[0], 10); j += m[0].length; }
          if (s[j] === " ") j++;
          i = j;
          const fresh = st.fresh;
          st.fresh = false;
          if (fresh && (RTF_SKIP.has(word) || (st.star && !RTF_KEEP_STARRED.has(word)))) { flush(); st.skip = true; continue; }
          if (word === "bin") { i += Math.max(0, param || 0); continue; }
          if (word === "ansicpg" && param) { flush(); cp = param; dec = decoder(cp === 65001 ? "utf-8" : "windows-" + cp); continue; }
          if (word === "uc") { st.uc = Math.max(0, param || 0); continue; }
          if (st.skip) continue;
          if (word === "u" && param !== null) {
            const code = param < 0 ? param + 65536 : param;
            emit(String.fromCharCode(code));
            ucSkip = st.uc;
            continue;
          }
          ucSkip = 0;
          if (word === "par" || word === "line" || word === "sect" || word === "page" || word === "row" || word === "softline") emit("\n");
          else if (word === "tab" || word === "cell" || word === "nestcell") emit("\t");
          else if (Object.prototype.hasOwnProperty.call(RTF_CHAR, word)) emit(RTF_CHAR[word]);
          continue;
        }
        if (d === "'") {
          const v = parseInt(s.substr(i + 2, 2), 16);
          i += 4;
          if (ucSkip > 0) { ucSkip--; continue; }
          st.fresh = false;
          if (!st.skip && !isNaN(v)) bytes.push(v);
          continue;
        }
        i += 2;
        if (d === "*") { st.star = true; continue; }
        st.fresh = false;
        if (ucSkip > 0) { ucSkip--; continue; }
        if (d === "\\" || d === "{" || d === "}") { if (!st.skip) bytes.push(d.charCodeAt(0)); }
        else if (d === "~") emit(" ");
        else if (d === "_") emit("-");
        else if (d === "\n" || d === "\r") emit("\n");
        continue;
      }
      if (c === "\r" || c === "\n") { i++; continue; }
      i++;
      st.fresh = false;
      if (ucSkip > 0) { ucSkip--; continue; }
      if (!st.skip) bytes.push(c.charCodeAt(0));
    }
    flush();
    return out.join("");
  }

  // ---------------------------------------------------------------- CFB (OLE2) and Word 97-2003
  function cfbOpen(u8) {
    const v = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
    if (u8.length < 512) fail("doc");
    const ss = 1 << v.getUint16(30, true), mss = 1 << v.getUint16(32, true);
    if (ss !== 512 && ss !== 4096) fail("doc");
    const nSect = Math.floor((u8.length - ss) / ss) + 1;
    const off = (s) => (s + 1) * ss;
    const fatSecs = [];
    for (let k = 0; k < 109; k++) { const s = v.getUint32(76 + 4 * k, true); if (s < 0xfffffffa) fatSecs.push(s); }
    let dif = v.getUint32(68, true), guard = 0;
    while (dif < 0xfffffffa && guard++ < 10000 && off(dif) + ss <= u8.length) {
      for (let k = 0; k < ss / 4 - 1; k++) { const s = v.getUint32(off(dif) + 4 * k, true); if (s < 0xfffffffa) fatSecs.push(s); }
      dif = v.getUint32(off(dif) + ss - 4, true);
    }
    const fat = [];
    for (const s of fatSecs) {
      if (off(s) + ss > u8.length) continue;
      for (let k = 0; k < ss / 4; k++) fat.push(v.getUint32(off(s) + 4 * k, true));
    }
    const chain = (start, table, limit) => {
      const out = [];
      for (let s = start, g = 0; s < 0xfffffffa && g < limit; g++) {
        if (s >= table.length) break;
        out.push(s);
        s = table[s];
      }
      return out;
    };
    const readChain = (start) => {
      const secs = chain(start, fat, nSect + 1);
      const out = new Uint8Array(secs.length * ss);
      secs.forEach((s, k) => { if (off(s) < u8.length) out.set(u8.subarray(off(s), Math.min(off(s) + ss, u8.length)), k * ss); });
      return out;
    };
    const dir = readChain(v.getUint32(48, true));
    const dv = new DataView(dir.buffer);
    const entries = [];
    for (let p = 0; p + 128 <= dir.length; p += 128) {
      const nl = dv.getUint16(p + 64, true);
      const type = dir[p + 66];
      if (!type || nl < 2 || nl > 64) { entries.push(null); continue; }
      const name = new TextDecoder("utf-16le").decode(dir.subarray(p, p + nl - 2));
      entries.push({ name, type, start: dv.getUint32(p + 116, true), size: dv.getUint32(p + 120, true) });
    }
    const rootE = entries[0];
    if (!rootE || rootE.type !== 5) fail("doc");
    const cutoff = v.getUint32(56, true) || 4096;
    let mini = null, miniFat = null;
    const stream = (name) => {
      const e = entries.find((x) => x && x.type === 2 && x.name === name);
      if (!e) return null;
      if (e.size < cutoff) {
        if (!mini) {
          mini = readChain(rootE.start);
          const mf = readChain(v.getUint32(60, true));
          const mv = new DataView(mf.buffer);
          miniFat = [];
          for (let k = 0; k + 4 <= mf.length; k += 4) miniFat.push(mv.getUint32(k, true));
        }
        const secs = chain(e.start, miniFat, Math.ceil(e.size / mss) + 1);
        const out = new Uint8Array(secs.length * mss);
        secs.forEach((s, k) => out.set(mini.subarray(s * mss, s * mss + mss), k * mss));
        return out.subarray(0, e.size);
      }
      return readChain(e.start).subarray(0, e.size);
    };
    return { names: entries.filter(Boolean).map((e) => e.name), stream };
  }

  // Word's special characters: fields keep their result (between 0x14 and 0x15), not their instruction.
  function cleanWordText(t) {
    let out = "", depth = 0;
    const inInstr = [];
    for (const ch of t) {
      const c = ch.charCodeAt(0);
      if (c === 0x13) { depth++; inInstr.push(true); continue; }
      if (c === 0x14) { if (depth) inInstr[depth - 1] = false; continue; }
      if (c === 0x15) { if (depth) { depth--; inInstr.pop(); } continue; }
      if (depth && inInstr[depth - 1]) continue;
      if (c === 0x0d || c === 0x0b || c === 0x0c) out += "\n";
      else if (c === 0x07) out += "\t";
      else if (c === 0x1e) out += "-";
      else if (c === 0x09) out += "\t";
      else if (c < 0x20 || c === 0x1f) continue;
      else out += ch;
    }
    return out.replace(/\t\n/g, "\n");
  }

  function docText(u8, opts) {
    const cfb = cfbOpen(u8);
    if (cfb.names.includes("EncryptionInfo") || cfb.names.includes("EncryptedPackage")) fail("password");
    const wd = cfb.stream("WordDocument");
    if (!wd) fail(cfb.names.includes("Workbook") || cfb.names.includes("Book") ? "unknown" : "doc");
    const v = new DataView(wd.buffer, wd.byteOffset, wd.byteLength);
    if (wd.length >= 2 && v.getUint16(0, true) === 0xa5dc) fail("doc-old");   // Word 6/95
    if (wd.length < 0x200 || v.getUint16(0, true) !== 0xa5ec) fail("doc");
    const nFib = v.getUint16(2, true), flags = v.getUint16(10, true);
    if (flags & 0x0100) fail("password");
    if (nFib < 0xc0) fail("doc-old");
    if (opts && opts.forceHeuristic) return docHeuristic(wd);
    try {
      const table = cfb.stream(flags & 0x0200 ? "1Table" : "0Table");
      if (!table) fail("doc");
      let p = 32;
      const csw = v.getUint16(p, true); p += 2 + csw * 2;
      const cslw = v.getUint16(p, true); p += 2;
      const lw = p; p += cslw * 4;
      const cbRgFcLcb = v.getUint16(p, true); p += 2;
      if (cbRgFcLcb < 34) fail("doc");
      const fcClx = v.getUint32(p + 33 * 8, true), lcbClx = v.getUint32(p + 33 * 8 + 4, true);
      let total = 0;
      for (let k = 3; k <= 10 && k < cslw; k++) if (k !== 6) total += v.getInt32(lw + 4 * k, true);
      if (!lcbClx || fcClx + lcbClx > table.length) fail("doc");
      const tv = new DataView(table.buffer, table.byteOffset, table.byteLength);
      let q = fcClx;
      const end = fcClx + lcbClx;
      while (q < end && table[q] === 0x01) q += 3 + tv.getUint16(q + 1, true);
      if (table[q] !== 0x02) fail("doc");
      const lcb = tv.getUint32(q + 1, true), plc = q + 5;
      const np = Math.floor((lcb - 4) / 12);
      if (np < 1 || plc + lcb > table.length) fail("doc");
      const cp1252 = new TextDecoder("windows-1252"), u16 = new TextDecoder("utf-16le");
      let text = "", cpDone = 0;
      for (let k = 0; k < np; k++) {
        const c0 = tv.getUint32(plc + 4 * k, true), c1 = tv.getUint32(plc + 4 * (k + 1), true);
        if (c1 <= c0) continue;
        let len = c1 - c0;
        if (total > 0 && cpDone >= total) break;
        if (total > 0 && cpDone + len > total) len = total - cpDone;
        cpDone += len;
        const fc = tv.getUint32(plc + 4 * (np + 1) + 8 * k + 2, true);
        if (fc & 0x40000000) {
          const o = (fc & 0x3fffffff) / 2;
          if (o + len > wd.length) fail("doc");
          text += cp1252.decode(wd.subarray(o, o + len));
        } else {
          if (fc + 2 * len > wd.length) fail("doc");
          text += u16.decode(wd.subarray(fc, fc + 2 * len));
        }
      }
      return cleanWordText(text);
    } catch (err) {
      if (err.code === "password" || err.code === "doc-old") throw err;
      return docHeuristic(wd);
    }
  }
  // Last resort for a damaged piece table: runs of readable UTF-16 or cp1252 text in the WordDocument stream.
  function docHeuristic(wd) {
    const runs = [];
    let cur = "";
    for (let i = 0x200; i + 1 < wd.length; i += 2) {
      const c = wd[i] | (wd[i + 1] << 8);
      if (c === 0x0d || c === 0x0b || c === 0x07) { cur += "\n"; continue; }
      if ((c >= 0x20 && c < 0x7f) || (c >= 0xa0 && c < 0x250) || c === 0x09 || c === 0x2013 || c === 0x2019 || c === 0x2022) cur += String.fromCharCode(c);
      else { if (nonSpace(cur) >= 4) runs.push(cur); cur = ""; }
    }
    if (nonSpace(cur) >= 4) runs.push(cur);
    let u16 = runs.join("\n");
    if (nonSpace(u16) < 40) {
      const t = new TextDecoder("windows-1252").decode(wd.subarray(0x200));
      u16 = (t.match(/[\x20-\x7e\xa0-\xff\t\r]{6,}/g) || []).join("\n").replace(/\r/g, "\n");
    }
    return u16;
  }

  // ---------------------------------------------------------------- PDF reading order
  // items: [{s, x, y, w, h}] in page space with y growing downwards (y = baseline, h = font height).
  // 1. Items on the same baseline are cut into fragments where the gap is wider than about a letter height.
  // 2. A region is split at a vertical gutter: an x that (almost) no fragment crosses, with fragments on both
  //    sides that overlap vertically. Fragments that do cross it (a full-width name or heading) cut the region
  //    into bands; in each band the left column is read before the right one. Recursive (three columns, a
  //    two-column skills list inside a column). Rows that pair up left and right on the same baselines are a
  //    table, read row by row.
  function median(a) { const b = a.slice().sort((x, y) => x - y); return b.length ? b[b.length >> 1] : 0; }
  function clusterLines(list) {
    const lines = [];
    const srt = list.slice().sort((a, b) => a.y - b.y || a.x0 - b.x0);
    for (const f of srt) {
      const L = lines[lines.length - 1];
      if (L && Math.abs(f.y - L.y) <= Math.max(1.5, 0.45 * Math.min(f.h, L.h))) L.items.push(f);
      else lines.push({ y: f.y, h: f.h, items: [f] });
    }
    for (const L of lines) L.items.sort((a, b) => a.x0 - b.x0);
    return lines;
  }
  function fragments(items) {
    const frags = [];
    for (const L of clusterLines(items.map((it) => ({ ...it, x0: it.x, x1: it.x + Math.max(0, it.w) })))) {
      let f = null;
      for (const it of L.items) {
        const gap = f ? it.x0 - f.x1 : 0;
        if (f && gap <= Math.max(0.9 * Math.max(it.h, f.h), 4)) {
          if (gap > 0.12 * it.h && !/\s$/.test(f.text) && !/^\s/.test(it.s)) f.text += " ";
          f.text += it.s;
          f.x1 = Math.max(f.x1, it.x1);
          f.h = Math.max(f.h, it.h);
        } else {
          f = { text: it.s, x0: it.x0, x1: it.x1, y: L.y, h: it.h };
          frags.push(f);
        }
      }
    }
    for (const f of frags) { f.text = f.text.replace(/\s+/g, " ").trim(); f.top = f.y - f.h; }
    return frags.filter((f) => f.text);
  }
  // Lines of one column, top to bottom. A line the PDF wrapped is joined back to the one above (multi-word skills
  // like "Power BI" must not be cut by a line break): the line above reaches the column's right edge, or this
  // one starts in lower case; same size, normal spacing, not a bullet. A wider vertical gap is a blank line.
  const BULLET = /^[-•*·▪●○■◦►▶➢✓✔–]\s|^\d{1,2}[.)]\s/;
  function linesOf(frags) {
    const rows = clusterLines(frags).map((L) => ({ y: L.y, h: Math.max(...L.items.map((f) => f.h)),
      x0: L.items[0].x0, x1: Math.max(...L.items.map((f) => f.x1)), text: L.items.map((f) => f.text).join("  "),
      n: L.items.length }));
    for (const r of rows) r.words = r.text.split(/\s+/).length;
    if (!rows.length) return [];
    const right = Math.max(...rows.map((r) => r.x1)), left = Math.min(...rows.map((r) => r.x0));
    const steps = [];
    for (let k = 1; k < rows.length; k++) { const d = rows[k].y - rows[k - 1].y; if (d < 3 * rows[k].h) steps.push(d); }
    const step = median(steps) || 1.2 * median(rows.map((r) => r.h));
    const out = [];
    let prev = null;
    for (const r of rows) {
      if (prev) {
        const dy = r.y - prev.y;
        const near = dy <= 1.6 * Math.max(r.h, prev.h) && Math.abs(r.h - prev.h) <= 0.15 * prev.h;
        const full = prev.x1 >= right - Math.max(0.1 * (right - left), 2 * prev.h) && prev.words >= 3 && prev.n === 1
          && !/[.!?)]$/.test(prev.text);
        const lower = /^\p{Ll}/u.test(r.text);
        if (near && (full || lower) && !BULLET.test(r.text) && r.x0 >= prev.x0 - prev.h && !/:$/.test(prev.text)) {
          const t = out[out.length - 1];
          out[out.length - 1] = /\p{L}-$/u.test(t) && lower ? t.slice(0, -1) + r.text : t + " " + r.text;
          prev = Object.assign({}, r, { x0: prev.x0 });
          continue;
        }
        if (dy > 1.5 * step && out[out.length - 1] !== "") out.push("");
      }
      out.push(r.text);
      prev = r;
    }
    return out;
  }
  function findGutter(frags) {
    const n = frags.length;
    let minX = Infinity, maxX = -Infinity;
    for (const f of frags) { minX = Math.min(minX, f.x0); maxX = Math.max(maxX, f.x1); }
    const mh = median(frags.map((f) => f.h)) || 10;
    const allow = Math.max(1, Math.floor(0.12 * n));
    let best = null, run = null;
    const step = Math.max(0.5, (maxX - minX) / 1500);
    for (let x = minX + step; x < maxX; x += step) {
      let cross = 0, left = 0, right = 0;
      for (const f of frags) {
        if (f.x1 <= x) left++;
        else if (f.x0 >= x) right++;
        else cross++;
      }
      const ok = left >= 3 && right >= 3 && cross <= allow;
      if (ok && run && run.cross === cross) { run.x1 = x; continue; }
      if (run && (!best || run.cross < best.cross || (run.cross === best.cross && run.x1 - run.x0 > best.x1 - best.x0))) best = run;
      run = ok ? { x0: x, x1: x, cross } : null;
    }
    if (run && (!best || run.cross < best.cross || (run.cross === best.cross && run.x1 - run.x0 > best.x1 - best.x0))) best = run;
    if (!best || best.x1 - best.x0 + step < 0.8 * mh) return null;
    const gx = (best.x0 + best.x1) / 2;
    const L = frags.filter((f) => f.x1 <= gx), R = frags.filter((f) => f.x0 >= gx);
    const span = (a) => [Math.min(...a.map((f) => f.top)), Math.max(...a.map((f) => f.y))];
    const [l0, l1] = span(L), [r0, r1] = span(R);
    const o0 = Math.max(l0, r0), o1 = Math.min(l1, r1);
    if (o1 - o0 < 2 * mh) return null;   // stacked blocks, not columns
    // full-width lines in between the two sides and little text on one side: right-aligned dates or a few
    // labels next to a single column, not a second column
    const chars = (a) => a.reduce((n, f) => n + f.text.length, 0);
    const between = frags.some((f) => f.x0 < gx && f.x1 > gx && f.top > o0 && f.y < o1);
    if (between && Math.min(chars(L), chars(R)) < 0.2 * (chars(L) + chars(R))) return null;
    // a table: nearly every left row has a right partner on the same baseline and the two sides are as long
    const rowsL = clusterLines(L), rowsR = clusterLines(R);
    const partner = (a, other) => other.some((b) => Math.abs(a.y - b.y) <= 0.45 * Math.min(a.h, b.h));
    const paired = rowsL.filter((a) => partner(a, rowsR)).length;
    const ratio = Math.min(rowsL.length, rowsR.length) / Math.max(rowsL.length, rowsR.length);
    if (paired >= 0.85 * Math.max(rowsL.length, rowsR.length) && ratio > 0.7) return null;
    // dates or labels beside entries: the lighter side is a few rows spread thin (a sidebar is a dense block)
    const small = chars(L) < chars(R) ? rowsL : rowsR;
    const sp = span(small === rowsL ? L : R);
    const density = small.length * 1.25 * mh / (sp[1] - sp[0] + mh);
    if (density < 0.55) return null;
    return gx;
  }
  function orderRegion(frags, depth, out) {
    const gx = frags.length >= 6 && depth < 4 ? findGutter(frags) : null;
    if (gx === null) { for (const l of linesOf(frags)) out.push(l); return; }
    const srt = frags.slice().sort((a, b) => a.top - b.top || a.x0 - b.x0);
    let band = [];
    const close = () => {
      if (!band.length) return;
      const L = band.filter((f) => f.x1 <= gx), R = band.filter((f) => f.x0 >= gx);
      orderRegion(L, depth + 1, out);
      if (L.length && R.length) out.push("");
      orderRegion(R, depth + 1, out);
      band = [];
    };
    let wide = [];   // consecutive full-width rows, read together (a wrapped paragraph stays one line)
    const flushWide = () => { for (const l of linesOf(wide)) out.push(l); wide = []; };
    for (let k = 0; k < srt.length; k++) {
      const f = srt[k];
      if (f.x0 < gx && f.x1 > gx) {
        close();
        wide.push(f);   // the crossing fragment and whatever shares its baseline
        while (k + 1 < srt.length && Math.abs(srt[k + 1].y - f.y) <= 0.45 * f.h) wide.push(srt[++k]);
      } else {
        if (wide.length) flushWide();
        band.push(f);
      }
    }
    flushWide();
    close();
  }
  function pdfLayout(items) {
    const out = [];
    orderRegion(fragments(items.filter((it) => typeof it.s === "string" && it.s.trim())), 0, out);
    return out.join("\n");
  }
  // The reading order pdf.js gives (content stream order, a new line when the baseline moves): the old /para-ti
  // reader, kept for the eval's before/after comparison.
  function pdfStreamOrder(items) {
    const lines = [];
    let line = "", lastY = null, lastEnd = null;
    for (const it of items) {
      if (lastY !== null && Math.abs(it.y - lastY) > 2 && line.trim()) { lines.push(line); line = ""; lastEnd = null; }
      if (lastEnd !== null && it.x - lastEnd > 1 && !line.endsWith(" ") && !it.s.startsWith(" ")) line += " ";
      line += it.s;
      lastY = it.y;
      lastEnd = it.x + (it.w || 0);
      if (it.eol) { lines.push(line); line = ""; lastY = null; lastEnd = null; }
    }
    if (line.trim()) lines.push(line);
    return lines.join("\n");
  }

  async function pdfItems(pdfjs, page) {
    const vp = page.getViewport({ scale: 1 });
    const tc = await page.getTextContent();
    const items = [];
    for (const it of tc.items) {
      if (typeof it.str !== "string") continue;
      const t = pdfjs.Util.transform(vp.transform, it.transform);
      const h = Math.hypot(t[2], t[3]) || Math.abs(it.height) || 10;
      const vertical = Math.abs(t[1]) > Math.abs(t[0]);
      items.push({ s: it.str, x: t[4], y: t[5], w: vertical ? h : it.width * vp.scale, h, eol: it.hasEOL });
    }
    return items;
  }

  async function pdfText(u8, env, progress) {
    const pdfjs = await env.pdfjs();
    let doc;
    try {
      doc = await pdfjs.getDocument({ data: u8.slice(), isEvalSupported: false, disableFontFace: true,
        useSystemFonts: false, disableAutoFetch: true, disableStream: true, disableRange: true, enableXfa: false,
        verbosity: 0 }).promise;
    } catch (err) {
      if (err && err.name === "PasswordException") fail("password");
      fail("pdf");
    }
    try {
      const n = Math.min(doc.numPages, MAX_PAGES);
      const texts = [], bare = [];
      for (let k = 1; k <= n; k++) {
        env.check();
        const page = await doc.getPage(k);
        const items = await pdfItems(pdfjs, page);
        const t = env.streamOrder ? pdfStreamOrder(items) : pdfLayout(items);
        texts.push(t);
        if (nonSpace(t) < OCR_MIN_CHARS) bare.push(k);
        page.cleanup();
      }
      const total = nonSpace(texts.join(""));
      if (bare.length && (total < 200 * n || bare.length === n)) {
        if (!env.ocr || !env.renderPage) {
          if (total < 40) fail("scanned");
        } else {
          const todo = bare.slice(0, MAX_OCR_PAGES);
          for (let j = 0; j < todo.length; j++) {
            env.check();
            if (progress) progress({ step: "ocr", page: j + 1, pages: todo.length, p: 0 });
            const page = await doc.getPage(todo[j]);
            const img = await env.renderPage(page);
            page.cleanup();
            texts[todo[j] - 1] = await env.ocr(img, (p) => progress && progress({ step: "ocr", page: j + 1, pages: todo.length, p }));
          }
        }
      }
      return texts.join("\n\n");
    } finally {
      doc.destroy();
    }
  }

  // ---------------------------------------------------------------- entry point
  // env: { pdfjs: async () => module, ocr: async (image, onProgress) => text (optional), renderPage: async (page)
  // => image (optional), imageFrom: async (blobOrBytes) => image (optional), check: () => void (throws to cancel) }
  async function extract(u8, name, type, env, progress) {
    env = Object.assign({ check() {} }, env || {});
    const kind = kindOf(u8, name, type);
    let text = null, how = kind;
    if (kind === "pdf") text = await pdfText(u8, env, progress);
    else if (kind === "zip") {
      const map = zipIndex(u8);
      if ((text = await docxText(u8, map)) !== null) how = "docx";
      else if ((text = await odtText(u8, map)) !== null) how = "odt";
      else {
        const pv = [...map.keys()].find((x) => /(^|\/)QuickLook\/Preview\.pdf$/i.test(x) || /^preview\.pdf$/i.test(x));
        const isPages = pv || [...map.keys()].some((x) => /^Index\/Document\.iwa$|^index\.xml$|^Index\.zip$/i.test(x));
        if (pv) { how = "pages"; text = await pdfText(await zipRead(u8, map, pv), env, progress); }
        else fail(isPages || /\.pages$/i.test(name || "") ? "pages" : "unknown");
      }
    } else if (kind === "cfb") { how = "doc"; text = docText(u8, env); }
    else if (kind === "rtf") text = rtfText(u8);
    else if (kind === "html") text = htmlText(decodeHtmlBytes(u8));
    else if (kind === "md") text = mdText(decodeText(u8));
    else if (kind === "txt") text = decodeText(u8);
    else if (kind === "image") {
      if (!env.ocr || !env.imageFrom) fail("ocr-off");
      const img = await env.imageFrom(u8, type);
      env.check();
      if (progress) progress({ step: "ocr", page: 1, pages: 1, p: 0 });
      text = await env.ocr(img, (p) => progress && progress({ step: "ocr", page: 1, pages: 1, p }));
    } else fail("unknown");
    text = (text || "").replace(/\r\n?/g, "\n").replace(/\u00a0/g, " ").replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, "");
    if (nonSpace(text) < 40) fail(kind === "pdf" ? "scanned-empty" : "empty");
    return { text, kind: how };
  }

  const api = { extract, kindOf, decodeText, htmlText, mdText, rtfText, docText, cfbOpen, docxXmlText, odfXmlText,
    zipIndex, zipRead, pdfLayout, pdfStreamOrder };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.CvRead = api;
})(typeof self !== "undefined" ? self : this);
