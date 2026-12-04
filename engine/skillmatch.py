"""Deterministic skills / job-title / seniority extractor (no AI, no network, stdlib only).

The same algorithm must run in the browser (phase 2: a CV parsed client-side), so everything here is
plain data-driven rules over three JSON files, with no Python-only behaviour that matters:

    engine/skills/skills.json   skills taxonomy   (built by skills/build.py from curated_*.txt + ESCO)
    engine/skills/titles.json   job titles        (same shape, "family" instead of "cat")
    engine/skills/rules.json    context groups, seniority words, years patterns, section headers

ALGORITHM (port this 1:1; every step is a pure function of the text and the three files)

1. NFC-normalise the text. Title and description are joined as  title + "\\n" + description ; tokens of the
   title are flagged (they count as "required" and are the only tokens read for titles and seniority).

2. Tokenise the ORIGINAL text with
       Python:  (?<![^\\W_])\\.?[^\\W_]+(?:[.&'’][^\\W_]+)*[+#]*
       JS:      /(?<![\\p{L}\\p{N}])\\.?[\\p{L}\\p{N}]+(?:[.&'’][\\p{L}\\p{N}]+)*[+#]*/gu
   i.e. runs of letters/digits; '.', '&' and apostrophes join two runs (node.js, asp.net, r&d, p&l, fp&a,
   don't); a leading '.' is kept when not preceded by a letter/digit (.net); trailing '+' / '#' are kept
   (c++, c#, f#, 3+). A leading French/Italian elision (l' d' j' n' s' c' m' t' qu' dell' all' nell'
   sull' dall', any case, followed by a letter) is cut off the token: l'anglais -> anglais. Hyphens,
   slashes and other punctuation split tokens ("front-end" -> front, end; "CI/CD" -> ci, cd). Each token
   keeps its original surface (for case rules), its character offsets and the kind of gap before it
   (brk: 0 soft, 1 comma, 2 newline, 3 other hard punctuation; see tokenize()).

3. Fold each token: lowercase, then the explicit map ß->ss ł->l ø->o æ->ae œ->oe đ->d ı->i ’->', then
   NFKD and drop combining marks (Unicode category Mn).  JS: s.toLowerCase() + same map +
   .normalize('NFKD').replace(/\\p{Mn}/gu, '').

4. Phrase lookup: a token trie built from every term of the taxonomy (terms are tokenised and folded
   with steps 2-3, so "Node.js", "node js" and "NodeJS" are just three terms). Scan left to right; at
   position i walk the trie as far as possible, never across a token whose brk > 0 (a phrase never spans
   a comma, a full stop, a colon, a bracket or a newline: "product, design" is not "product design").
   If a token has no child, ends in "s" and has >= 5 characters, the token without the final "s" is
   tried, then (>= 6 characters, ending in "es") without the final "es" (plural fallback; never for
   case-sensitive entries). Among the trie nodes reached that carry entries, take the LONGEST one whose
   entry list has an entry that is accepted or pending (below); emit it and continue at its end.
   Otherwise move to i + 1. Matches never overlap.

5. Each trie entry is (item, rule). A rule may have:
     cs  list of exact surfaces (original tokens joined by one space): the text must show one of them;
     vn / vp  veto when the next / previous token (folded) is in the list;
     on / op  accept at once when the next / previous token is in the list;
     ctx  name of a context group in rules.json: accept only if, within `window` tokens on either side
          of the match, there is a token from the group's words, or an accepted match of an item whose
          id is in group.skills or whose category is in group.cats.
   Order: cs fails -> rejected; veto -> rejected; on/op satisfied -> accepted; ctx -> pending;
   on/op present but not satisfied (and no ctx) -> rejected; otherwise accepted.
   In an entry list the first accepted entry wins (build.py puts rule-bearing entries first); if none is
   accepted but one is pending, the match is pending. Pending matches are resolved after the scan, in text
   order, by checking ctx against the accepted matches; repeat while something new is accepted (at most 3
   rounds); the rest are dropped.

5b. Paraphrase layer (skills only; skills.json "para", built from curated_para.txt): a list of
   [item_index, slots]. A slot is a list of alternatives; an alternative is one or more folded tokens joined
   by one space, matched against consecutive tokens; a token of an alternative ending in "*" matches any
   folded token that starts with the text before the "*", any other must equal the folded token. Alternatives
   are tried in list order with backtracking (the first one that completes the whole pattern wins). A slot
   ["~N"] (N <= 3, never first or last) skips 0..N arbitrary tokens, trying the shortest skip first. Every
   token of a paraphrase match after its first one must have brk <= 1 (a paraphrase may cross a comma, never a
   full stop, colon, bracket or newline). At each position i every pattern whose first slot accepts toks[i] is
   tried in list order (first matching skip choice wins; one match per pattern per start). A paraphrase match
   is dropped when an accepted step-4/5 match of the same item overlaps it, and (job ads only, as for
   dictionary matches) when the guards of step 6 veto it; otherwise it counts as one more occurrence of the item, exactly like a dictionary match.
   Example: "manag* ~3 key accoun*" finds "manage our largest key accounts".

5c. Item metadata, used by matching (phase 2), not by extraction: "broad": true marks a generic, weakly
   discriminating skill (process improvement, business development) that matching should down-weight;
   "implies": [ids] gives parent skills credited when the item is present (postgresql -> sql,
   react -> javascript, pytorch -> machine_learning). Extraction output never adds implied ids.

6. Guards (rules.guards; skills only, never spoken languages): a match is dropped when
   (a) the next token (no break) is a team word or a next_veto word ("Product Management team",
       "Impact Recruiting Solutions", "ML engineers", "Recruiting privacy policy"), or the previous token
       is a team word, or the two previous tokens are team word + link word ("equipo de reclutamiento");
       items whose category is in guards.team_exempt_cats skip (a) ("Scrum team" names the method);
   (b) a degree word sits within degree_window tokens before it, looking back across commas (brk 1) but
       not across other breaks ("Bachelor in Data Science, Statistics");
   (c) a degree_after phrase sits within degree_after_window tokens after it on the same line
       ("... Operations Management, or a related field").

7. Segments and sections (for required / nice-to-have, dropping company text, years): the description is
   split into lines and lines into sentences (after '.', ';', '!' or '?' followed by whitespace, and at
   '•'). A line is a HEADER when (i) the tokens before a ':' found in its first 60 characters equal a header
   phrase, or (ii) it has <= header_max_tokens tokens and its tokens equal a header phrase, start with a
   multi-token header phrase, or start with any header phrase and the line ends with ':' ; 'edu' headers
   must equal the whole line; or (iii) it is heading-like (<= 5 tokens, not ending in '.', ',' or ';')
   and starts with an about_prefixes phrase ("About Moss", "Acerca del Grupo X") -> about.
   A header switches the current section to req, nice, resp, about or edu. An edu section lasts at most
   edu_max_lines non-empty lines; inside about/edu, a heading-like line that is not a header resets the
   section to none. A segment containing an inline "nice" phrase is nice; else an inline "req" phrase makes
   it req; else an inline "about" phrase ("we are a", "backed by", "te ofrecemos", "integrates with")
   makes it about; else it takes the current section (none at the start). Title tokens are req.
   A skill is REQUIRED if any occurrence is in a req segment, NICE if it has a nice occurrence and no
   req one. Skills whose every occurrence lies in about or edu segments are dropped.
   (Phrase checks use an index by first token; the result is the same as a plain scan.)

8. years_min, seniority: see rules.json ("years", "seniority"). years_min is the maximum counted mention
   outside nice/about/edu segments (else outside about/edu). Seniority comes from title tokens (highest
   rank wins); if the title has none, from years_min (0-1 junior, 2-4 mid, 5+ senior). For a CV
   (extract_profile) the seniority comes from the first short line holding a title (the headline).

9. Titles: the same scan (steps 4-5, no guards) with titles.json over the title tokens only.

The text is untrusted data: it is only tokenised and looked up in fixed tables.
"""
import json
import os
import re
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.join(HERE, "skills")

ELISION_RX = re.compile(r"^(?:[ldjnscmt]|qu|dell|all|nell|sull|dall)['’](?=[^\W\d_])", re.I)
TOKEN_RX = re.compile(r"(?<![^\W_])\.?[^\W_]+(?:[.&'’][^\W_]+)*[+#]*")
_FOLD_MAP = str.maketrans({"ß": "ss", "ł": "l", "ø": "o", "æ": "ae", "œ": "oe", "đ": "d", "ı": "i", "’": "'"})
BS_N = chr(10)
SEG_SPLIT = re.compile(r"(?<=[.;!?])\s+|•")
MAX_PENDING_ROUNDS = 3
PLURAL_MIN_LEN = 5


# =============================================================================================
# Text primitives

def fold(s):
    """Lowercase, explicit letter map, strip accents. Pure; mirrored in JS."""
    s = s.lower().translate(_FOLD_MAP)
    if s.isascii():
        return s
    return "".join(c for c in unicodedata.normalize("NFKD", s) if unicodedata.category(c) != "Mn")


HARD_BREAK = set(",;:()[]{}.!?|•·\"“”<>=*\n")


def tokenize(text):
    """[(folded, original, start, end, brk)] over NFC text. brk describes the gap before the token:
    2 = it contains a newline, 3 = other hard punctuation (HARD_BREAK: . ; : ( ) ...), 1 = only a comma,
    0 = only spaces, hyphens, slashes, '&', '+', apostrophes or other soft characters.
    Phrases never span brk > 0; the degree guard looks across commas (brk 1) but not across 2 or 3."""
    out = []
    prev_end = 0
    for m in TOKEN_RX.finditer(text):
        o = m.group(0)
        start = m.start()
        el = ELISION_RX.match(o)
        if el:  # French / Italian elision: l'anglais -> anglais, d'Excel -> Excel
            o = o[el.end():]
            start += el.end()
        gap = text[prev_end:start]
        if "\n" in gap:
            brk = 2
        elif any(c in HARD_BREAK and c != "," for c in gap):
            brk = 3
        else:
            brk = 1 if "," in gap else 0
        out.append((o.lower() if o.isascii() else fold(o), o, start, m.end(), brk))
        prev_end = m.end()
    return out


def phrase_tokens(s):
    """Folded tokens of a term or a rules.json phrase."""
    return [t[0] for t in tokenize(unicodedata.normalize("NFC", s))]


_RULE_RX = re.compile(r"^(=?)(.*?)(?:\{([^}]*)\})?$", re.S)


def parse_term(term):
    """'=Go{ctx:tech;vn:to}' -> ('go', {'cs': ['Go'], 'ctx': 'tech', 'vn': ['to']}) ; 'python' -> ('python', None).
    Rule keys inside {} are separated by ';' when written in rules.json and by ';' inside braces in the
    curated files (the files split terms on ';' only outside braces)."""
    m = _RULE_RX.match(term.strip())
    cs, body, rules = m.group(1), m.group(2).strip(), m.group(3)
    toks = phrase_tokens(body)
    if not toks:
        return None, None
    rule = {}
    if cs:
        rule["cs"] = [" ".join(t[1] for t in tokenize(unicodedata.normalize("NFC", body)))]
    if rules:
        for part in rules.split(";"):
            if not part.strip():
                continue
            k, _, v = part.partition(":")
            k = k.strip()
            if k == "ctx":
                rule["ctx"] = v.strip()
            elif k in ("vn", "vp", "on", "op"):
                rule[k] = [fold(x.strip()) for x in v.split(",") if x.strip()]
            else:
                raise ValueError(f"unknown rule key {k!r} in {term!r}")
    return " ".join(toks), (rule or None)


def split_terms(field):
    """Split a curated 'terms' field on ';' outside {...}."""
    out, depth, cur = [], 0, []
    for ch in field:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        if ch == ";" and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [t.strip() for t in out if t.strip()]


# =============================================================================================
# Taxonomy

class Trie:
    """node = [children: dict token -> node, entries: list of (item_index, rule) or None]"""

    def __init__(self):
        self.root = [{}, None]

    def add(self, phrase, item, rule):
        node = self.root
        for tok in phrase.split(" "):
            node = node[0].setdefault(tok, [{}, None])
        if node[1] is None:
            node[1] = []
        node[1].append((item, rule))


class Taxonomy:
    """Loaded skills.json + titles.json + rules.json, with tries. Load once and reuse."""

    def __init__(self, skills, titles, rules):
        self.skills, self.titles, self.rules = skills, titles, rules
        # rules.json is part of the version: a change to context groups, seniority words or sections must re-extract
        # every job (skills_pass keys its fingerprint and its incremental cursor on this string)
        self.version = skills.get("version", "") + "+" + titles.get("version", "") + "+" + rules_version(rules)
        self.skill_items = skills["items"]
        self.title_items = titles["items"]
        self.skill_trie = self._trie(skills)
        self.title_trie = self._trie(titles)
        self.para = skills.get("para", [])
        self.para_lit, self.para_pre = {}, {}
        for pi, (_item, slots) in enumerate(self.para):
            for alt in slots[0]:
                if alt.endswith("*"):
                    self.para_pre.setdefault(alt[:3], []).append((alt[:-1], pi))
                else:
                    self.para_lit.setdefault(alt, []).append(pi)
        self.window = rules.get("window", 8)
        self.ctx = {}
        for name, g in rules["ctx"].items():
            self.ctx[name] = (set(g.get("words", [])), set(g.get("cats", [])), set(g.get("skills", [])))
        sen = rules["seniority"]
        self.sen_rank = {lvl: i for i, lvl in enumerate(sen["rank"])}
        self.sen_trie = Trie()
        self.sen_items = []
        for lvl, terms in sen["terms"].items():
            for t in terms:
                ph, rule = parse_term(t)
                if ph:
                    self.sen_items.append({"id": lvl})
                    self.sen_trie.add(ph, len(self.sen_items) - 1, rule)
        self.sen_years = sen["years"]
        y = rules["years"]
        self.year_words = set(y["year_words"])
        self.exp_words = set(y["exp_words"])
        self.min_words = set(y["min_words"])
        self.range_words = set(y["range_words"])
        self.number_words = y["number_words"]
        self.year_skip = [phrase_tokens(x) for x in y.get("skip_segment", [])]
        sec = rules["sections"]
        self.header_max = sec.get("header_max_tokens", 8)
        self.headers = [(phrase_tokens(h), kind) for kind, hs in sec["headers"].items() for h in hs]
        self.headers.sort(key=lambda x: -len(x[0]))
        self.inline = {k: _phrase_index([phrase_tokens(p) for p in v]) for k, v in sec["inline"].items()}
        self.header_index = {}
        for ph, kind in self.headers:
            if ph:
                self.header_index.setdefault(" ".join(ph), kind)
        self.preamble_about = bool(sec.get("preamble_is_about"))
        self.edu_max_lines = sec.get("edu_max_lines", 4)
        self.about_prefixes = [phrase_tokens(x) for x in sec.get("about_prefixes", [])]
        g = rules.get("guards", {})
        self.team_words = set(g.get("team_words", []))
        self.team_exempt = set(g.get("team_exempt_cats", []))
        self.link_words = set(g.get("link_words", []))
        self.next_veto = set(g.get("next_veto", []))
        self.degree_words = set(g.get("degree_words", []))
        self.degree_window = g.get("degree_window", 6)
        self.degree_after = [phrase_tokens(x) for x in g.get("degree_after", [])]
        self.degree_after_window = g.get("degree_after_window", 15)

    @staticmethod
    def _trie(data):
        t = Trie()
        rules = data.get("rules", [])
        for phrase, entries in data["terms"].items():
            for item, ri in entries:
                t.add(phrase, item, rules[ri] if ri >= 0 else None)
        return t


def rules_version(rules):
    """12 hex of sha1 over rules.json in canonical form (key order and whitespace do not matter)."""
    import hashlib
    body = json.dumps(rules, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]


_DEFAULT = None


def load(skills_dir=SKILLS_DIR):
    """Taxonomy from skills_dir (cached for the default dir)."""
    global _DEFAULT
    if skills_dir == SKILLS_DIR and _DEFAULT is not None:
        return _DEFAULT
    with open(os.path.join(skills_dir, "skills.json"), encoding="utf-8") as f:
        skills = json.load(f)
    with open(os.path.join(skills_dir, "titles.json"), encoding="utf-8") as f:
        titles = json.load(f)
    with open(os.path.join(skills_dir, "rules.json"), encoding="utf-8") as f:
        rules = json.load(f)
    tax = Taxonomy(skills, titles, rules)
    if skills_dir == SKILLS_DIR:
        _DEFAULT = tax
    return tax


# =============================================================================================
# Scan

def _check(rule, toks, i, j):
    """'ok' | 'no' | 'ctx' for one entry rule on match toks[i:j]."""
    if rule is None:
        return "ok"
    cs = rule.get("cs")
    if cs and " ".join(t[1] for t in toks[i:j]) not in cs:
        return "no"
    nxt = toks[j][0] if j < len(toks) else None
    prv = toks[i - 1][0] if i > 0 else None
    if nxt is not None and nxt in rule.get("vn", ()):
        return "no"
    if prv is not None and prv in rule.get("vp", ()):
        return "no"
    on, op = rule.get("on"), rule.get("op")
    if (on and nxt in on) or (op and prv in op):
        return "ok"
    if rule.get("ctx"):
        return "ctx"
    if on or op:
        return "no"
    return "ok"


def _scan(trie, toks, lo=0, hi=None):
    """Longest-match scan over toks[lo:hi]. Returns [[start, end, item, status, entries]] with status
    'ok' or 'ctx' (entries kept for the pending resolution)."""
    hi = len(toks) if hi is None else hi
    out = []
    i = lo
    root = trie.root
    while i < hi:
        node, j, best = root, i, None
        plural = False
        while j < hi:
            if j > i and toks[j][4]:
                break
            tok = toks[j][0]
            child = node[0].get(tok)
            if child is None and len(tok) >= PLURAL_MIN_LEN and tok.endswith("s"):
                child = node[0].get(tok[:-1])
                if child is None and len(tok) >= 6 and tok.endswith("es"):
                    child = node[0].get(tok[:-2])
                if child is not None:
                    plural = True
            if child is None:
                break
            node = child
            j += 1
            if node[1]:
                res = _resolve_entries(node[1], toks, i, j, plural)
                if res is not None:
                    best = (j, res)
        if best is None:
            i += 1
            continue
        j, (status, item, entries) = best
        out.append([i, j, item, status, entries])
        i = j
    return out


def _resolve_entries(entries, toks, i, j, plural):
    pending = []
    for item, rule in entries:
        if plural and rule and rule.get("cs"):
            continue
        st = _check(rule, toks, i, j)
        if st == "ok":
            return ("ok", item, None)
        if st == "ctx":
            pending.append((item, rule))
    if pending:
        return ("ctx", pending[0][0], pending)
    return None


def _ctx_ok(tax, items, group, toks, m, accepted):
    words, cats, ids = tax.ctx[group]
    w = tax.window
    a, b = m[0], m[1]
    for k in range(max(0, a - w), min(len(toks), b + w)):
        if (k < a or k >= b) and toks[k][0] in words:
            return True
    if cats or ids:
        for o in accepted:
            if o is m or o[1] <= a - w or o[0] >= b + w:
                continue
            it = items[o[2]]
            if it["id"] in ids or it.get("cat") in cats:
                return True
    return False


def guarded(tax, toks, a, b, cat=None):
    """True when rules.guards vetoes the skill match toks[a:b] (team / company / notice names, fields of study).
    cat is the item's category: categories in guards.team_exempt_cats skip the team / company check (a)."""
    n = len(toks)
    if cat in tax.team_exempt:
        pass
    elif b < n and not toks[b][4] and (toks[b][0] in tax.team_words or toks[b][0] in tax.next_veto):
        return True
    if cat not in tax.team_exempt and a >= 1 and not toks[a][4]:
        p1 = toks[a - 1][0]
        if p1 in tax.team_words:
            return True
        if a >= 2 and p1 in tax.link_words and not toks[a - 1][4] and toks[a - 2][0] in tax.team_words:
            return True
    k = a - 1
    while k >= 0 and k >= a - tax.degree_window:
        if toks[k + 1][4] >= 2:
            break
        if toks[k][0] in tax.degree_words:
            return True
        k -= 1
    if tax.degree_after:
        e = b
        while e < n and e < b + tax.degree_after_window and toks[e][4] < 2:
            e += 1
        after = [t[0] for t in toks[b:e]]
        if any(_contains(after, ph) for ph in tax.degree_after if ph):
            return True
    return False


def _alt_end(alt, toks, pos, start):
    """End index when the alternative (folded tokens joined by ' ', the last may end in '*') matches at pos."""
    for w in alt.split(" "):
        if pos >= len(toks) or (pos > start and toks[pos][4] > 1):
            return None
        tok = toks[pos][0]
        if not (tok.startswith(w[:-1]) if w.endswith("*") else tok == w):
            return None
        pos += 1
    return pos


def _para_match(slots, k, toks, pos, start):
    """End index of a match of slots[k:] at toks[pos], or None (step 5b)."""
    if k == len(slots):
        return pos
    slot = slots[k]
    if slot[0].startswith("~"):
        for g in range(int(slot[0][1:]) + 1):
            if g and (pos + g - 1 >= len(toks) or toks[pos + g - 1][4] > 1):
                break
            r = _para_match(slots, k + 1, toks, pos + g, start)
            if r is not None:
                return r
        return None
    for alt in slot:
        e = _alt_end(alt, toks, pos, start)
        if e is not None:
            r = _para_match(slots, k + 1, toks, e, start)
            if r is not None:
                return r
    return None


def _last_ok(slot, words):
    """Can the last slot match some token of the text? (a pure speed-up: patterns that cannot end are skipped)"""
    for alt in slot:
        w = alt.split(" ")[-1]
        if any(x.startswith(w[:-1]) for x in words) if w.endswith("*") else w in words:
            return True
    return False


def para_scan(tax, toks):
    """Paraphrase matches [[start, end, item]] (step 5b), in text order."""
    out = []
    if not tax.para:
        return out
    words = {t[0] for t in toks}
    dead = {pi for pi, (_item, slots) in enumerate(tax.para) if not _last_ok(slots[-1], words)}
    for i, t in enumerate(toks):
        tok = t[0]
        cands = [pi for pi in tax.para_lit.get(tok, ()) if pi not in dead]
        for pre, pi in tax.para_pre.get(tok[:3], ()):
            if pi not in dead and tok.startswith(pre):
                cands.append(pi)
        for pi in sorted(set(cands)):
            item, slots = tax.para[pi]
            j = _para_match(slots, 0, toks, i, i)
            if j is not None:
                out.append([i, j, item])
    return out


def _merge_para(tax, toks, acc, guard=True):
    """acc (accepted dictionary matches) + paraphrase matches not overlapping a match of the same item."""
    para = para_scan(tax, toks)
    if not para:
        return acc
    spans = {}
    for m in acc:
        spans.setdefault(m[2], []).append((m[0], m[1]))
    out = list(acc)
    for a, b, item in para:
        if any(x < b and a < y for x, y in spans.get(item, ())):
            continue
        if guard and guarded(tax, toks, a, b, tax.skill_items[item].get("cat")):
            continue
        spans.setdefault(item, []).append((a, b))
        out.append([a, b, item, "ok", None])
    out.sort(key=lambda m: m[0])
    return out


def _finalize(tax, items, toks, matches):
    """Resolve pending (ctx) matches; return accepted [start, end, item]."""
    accepted = [m for m in matches if m[3] == "ok"]
    pending = [m for m in matches if m[3] == "ctx"]
    for _ in range(MAX_PENDING_ROUNDS):
        if not pending:
            break
        still, changed = [], False
        for m in pending:
            hit = None
            for item, rule in m[4]:
                if _ctx_ok(tax, items, rule["ctx"], toks, m, accepted):
                    hit = item
                    break
            if hit is None:
                still.append(m)
            else:
                m[2], m[3] = hit, "ok"
                accepted.append(m)
                changed = True
        pending = still
        if not changed:
            break
    accepted.sort(key=lambda m: m[0])
    return accepted


# =============================================================================================
# Segments, sections, years, seniority

def _starts(seq, phrase):
    return len(seq) >= len(phrase) and seq[:len(phrase)] == phrase


def _phrase_index(phrases):
    """{first token: [phrases]} for fast 'does this token list contain any of the phrases' checks."""
    idx = {}
    for ph in phrases:
        if ph:
            idx.setdefault(ph[0], []).append(ph)
    return idx


def _has_any(seq, idx):
    """True when seq contains one of the indexed phrases as a contiguous run."""
    for k, tok in enumerate(seq):
        for ph in idx.get(tok, ()):
            if seq[k:k + len(ph)] == ph:
                return True
    return False


def _contains(seq, phrase):
    n = len(phrase)
    first = phrase[0]
    for k in range(len(seq) - n + 1):
        if seq[k] == first and seq[k:k + n] == phrase:
            return True
    return False


def _header_kind(tax, line, ltoks, pre):
    """Section kind when the line is a header, else None (rules in the module docstring, step 6)."""
    if pre:
        kind = tax.header_index.get(" ".join(pre))
        if kind and kind != "edu":
            return kind
    if 0 < len(ltoks) <= tax.header_max:
        stripped = line.strip().rstrip("*_ ").strip()
        for ph, kind in tax.headers:
            if kind == "edu" and ltoks != ph:
                continue
            if ltoks == ph or (len(ph) >= 2 and _starts(ltoks, ph)) or (stripped.endswith(":") and _starts(ltoks, ph)):
                return kind
        if len(ltoks) <= 5 and _heading_like(line, len(ltoks)) and any(_starts(ltoks, ph) for ph in tax.about_prefixes if ph):
            return "about"
    return None


def _lines(text, toks, body_start, k):
    """Yield (line, line_start, token_lo, token_hi, tokens_before_colon) for the body lines."""
    pos, n = body_start, len(toks)
    for line in text[body_start:].split(BS_N):
        line_end = pos + len(line)
        k0 = k
        while k < n and toks[k][2] < line_end:
            k += 1
        colon = line.find(":")
        pre = [t[0] for t in toks[k0:k] if t[2] < pos + colon] if 0 < colon <= 60 else None
        yield line, pos, k0, k, pre
        pos = line_end + 1


def _heading_like(line, ntok):
    """A short line that is not a sentence: 1-6 tokens and not ending in '.', ',' or ';'."""
    st = line.strip().strip("-*•·# ").strip()
    return 0 < ntok <= 6 and bool(st) and st[-1] not in ".,;"


def _has_header(tax, text, toks, body_start, k):
    for line, pos, k0, k1, pre in _lines(text, toks, body_start, k):
        if _header_kind(tax, line, [t[0] for t in toks[k0:k1]], pre):
            return True
    return False


def segment_status(tax, text, toks, body_start):
    """Status per token: 'req' | 'nice' | 'resp' | 'about' | '' ; title tokens (start < body_start) are 'req'.
    With sections.preamble_is_about, the text before the first header is 'about' when the ad has a header."""
    status = [""] * len(toks)
    k = 0
    n = len(toks)
    while k < n and toks[k][2] < body_start:
        status[k] = "req"
        k += 1
    section = "about" if tax.preamble_about and _has_header(tax, text, toks, body_start, k) else ""
    for line, pos, k0, k1, pre in _lines(text, toks, body_start, k):
        kind = _header_kind(tax, line, [t[0] for t in toks[k0:k1]], pre)
        if kind:
            section = kind
            edu_left = tax.edu_max_lines
        elif section == "edu" and k1 > k0:
            edu_left -= 1
            if edu_left < 0:
                section = ""
        elif section in ("about", "edu") and _heading_like(line, k1 - k0):
            section = ""  # an unknown heading or a bare list item ends the company / education block
        cuts = [mm.end() for mm in SEG_SPLIT.finditer(line)] + [len(line)]
        kk = k0
        for c in cuts:
            seg_end = pos + c
            s0 = kk
            while kk < k1 and toks[kk][2] < seg_end:
                kk += 1
            stoks = [t[0] for t in toks[s0:kk]]
            st = section
            if stoks:
                if _has_any(stoks, tax.inline["nice"]):
                    st = "nice"
                elif _has_any(stoks, tax.inline["req"]):
                    st = "req"
                elif _has_any(stoks, tax.inline.get("about", {})):
                    st = "about"
            for q in range(s0, kk):
                status[q] = st
    return status


def _num(tax, tok):
    m = re.match(r"^(\d{1,2})\+?$", tok)
    if m:
        return int(m.group(1)), False
    m = re.match(r"^(\d{1,2})\+?(yrs?|years?|anos?|jahre)$", tok)
    if m:
        return int(m.group(1)), True
    v = tax.number_words.get(tok)
    return (v, False) if v is not None else (None, False)


_FILLERS = {"or", "more", "plus", "mas", "mais", "oder", "mehr", "ou", "o"}


def years_mentions(tax, toks, status):
    """[(years, status)] for 'N years of experience'-style mentions. See rules.json years._doc."""
    out = []
    n = len(toks)
    for i in range(n):
        v, has_year = _num(tax, toks[i][0])
        if v is None:
            continue
        y = i if has_year else None
        if y is None:
            for d in (1, 2, 3):
                if i + d >= n:
                    break
                t = toks[i + d][0]
                if t in tax.year_words:
                    y = i + d
                    break
                if t not in _FILLERS:
                    break
        if y is None:
            continue
        ev = any(toks[k][0] in tax.exp_words for k in range(y + 1, min(n, y + 7)))
        ev = ev or any(toks[k][0] in tax.exp_words for k in range(max(0, i - 6), i))
        ev = ev or any(toks[k][0] in tax.min_words for k in range(max(0, i - 3), i))
        if not ev:
            continue
        lo = v
        if i >= 1:
            p, _ = _num(tax, toks[i - 1][0])
            if p is not None and p < v:
                lo = p
            elif i >= 2 and toks[i - 1][0] in tax.range_words:
                p, _ = _num(tax, toks[i - 2][0])
                if p is not None and p < v:
                    lo = p
        a0, b0 = i, i
        while a0 > 0 and toks[a0][4] == 0 and i - a0 < 25:
            a0 -= 1
        while b0 + 1 < n and toks[b0 + 1][4] == 0 and b0 - i < 25:
            b0 += 1
        seg = [t[0] for t in toks[a0:b0 + 1]]
        if any(_contains(seg, ph) for ph in tax.year_skip if ph):
            continue
        if 0 <= lo <= 20:
            out.append((lo, status[i]))
    return out


def years_min_of(mentions):
    keep = [v for v, st in mentions if st not in ("nice", "about", "edu")]
    if keep:
        return max(keep)
    rest = [v for v, st in mentions if st not in ("about", "edu")]
    return max(rest) if rest else None


def seniority_of(tax, title_toks, years_min=None):
    """(level, source) with source 'title' | 'years' | None."""
    best = None
    for m in _finalize(tax, tax.sen_items, title_toks, _scan(tax.sen_trie, title_toks)):
        lvl = tax.sen_items[m[2]]["id"]
        if best is None or tax.sen_rank[lvl] > tax.sen_rank[best]:
            best = lvl
    if best:
        return best, "title"
    if years_min is not None:
        y = tax.sen_years
        return ("junior" if years_min <= y["junior_max"] else "mid" if years_min <= y["mid_max"] else "senior"), "years"
    return None, None


# =============================================================================================
# Public API

def match_titles(tax, title):
    """Title ids found in a title string, in order, unique."""
    toks = tokenize(unicodedata.normalize("NFC", title or ""))
    acc = _finalize(tax, tax.title_items, toks, _scan(tax.title_trie, toks))
    out = []
    for m in acc:
        tid = tax.title_items[m[2]]["id"]
        if tid not in out:
            out.append(tid)
    return out


def extract(title, description, tax=None, drop_about=True):
    """Skills, required / nice, titles, seniority and years for one job ad. Pure, deterministic.

    Returns {"skills": {id: count}, "required": [ids], "nice": [ids], "titles": [ids],
             "seniority": level|None, "seniority_from": "title"|"years"|None, "years_min": int|None}
    Ids are listed in order of first appearance."""
    tax = tax or load()
    title = unicodedata.normalize("NFC", title or "")
    body = unicodedata.normalize("NFC", description or "")
    text = title + "\n" + body
    body_start = len(title) + 1
    toks = tokenize(text)
    n_title = 0
    while n_title < len(toks) and toks[n_title][2] < body_start:
        n_title += 1
    status = segment_status(tax, text, toks, body_start)
    acc = _finalize(tax, tax.skill_items, toks, _scan(tax.skill_trie, toks))
    acc = [m for m in acc if tax.skill_items[m[2]].get("cat") == "idioma"
           or not guarded(tax, toks, m[0], m[1], tax.skill_items[m[2]].get("cat"))]
    acc = _merge_para(tax, toks, acc)
    counts, req, nice, seen_status = {}, [], [], {}
    for a, b, item, *_ in acc:
        sid = tax.skill_items[item]["id"]
        counts[sid] = counts.get(sid, 0) + 1
        seen_status.setdefault(sid, set()).add(status[a])
    skills = {}
    for sid, c in counts.items():
        sts = seen_status[sid]
        if drop_about and sts <= {"about", "edu"}:
            continue
        skills[sid] = c
        if "req" in sts:
            req.append(sid)
        elif "nice" in sts:
            nice.append(sid)
    years = years_min_of(years_mentions(tax, toks, status))
    title_toks = toks[:n_title]
    titles = []
    for m in _finalize(tax, tax.title_items, title_toks, _scan(tax.title_trie, title_toks)):
        tid = tax.title_items[m[2]]["id"]
        if tid not in titles:
            titles.append(tid)
    level, src = seniority_of(tax, title_toks, years)
    return {"skills": skills, "required": req, "nice": nice, "titles": titles,
            "seniority": level, "seniority_from": src, "years_min": years}


def extract_profile(text, tax=None):
    """A CV (plain text) -> editable profile: skills (with counts), languages, titles, seniority, years.
    Titles are read from short lines (<= 8 tokens), where CVs put headlines and role names; the seniority
    comes from the first such line with a title (the headline), else from years; years from explicit
    'N years of experience' phrases. Same rules as extract()."""
    tax = tax or load()
    text = unicodedata.normalize("NFC", text or "")
    toks = tokenize(text)
    acc = _finalize(tax, tax.skill_items, toks, _scan(tax.skill_trie, toks))
    acc = _merge_para(tax, toks, acc, guard=False)
    counts = {}
    for a, b, item, *_ in acc:
        sid = tax.skill_items[item]["id"]
        counts[sid] = counts.get(sid, 0) + 1
    langs = [s for s in counts if s.startswith("lang_")]
    skills = {s: c for s, c in counts.items() if not s.startswith("lang_")}
    titles, level = [], None
    for line in text.split(BS_N):
        lt = tokenize(line)
        if 0 < len(lt) <= 8:
            found = [tax.title_items[m[2]]["id"] for m in _finalize(tax, tax.title_items, lt, _scan(tax.title_trie, lt))]
            if found and not titles:  # the first title line is the headline: it sets the seniority
                level, _ = seniority_of(tax, lt)
            for tid in found:
                if tid not in titles:
                    titles.append(tid)
    years = years_min_of(years_mentions(tax, toks, [""] * len(toks)))
    src = "title" if level else None
    if level is None and years is not None:
        level, src = seniority_of(tax, [], years)
    return {"skills": skills, "languages": langs, "titles": titles, "seniority": level,
            "seniority_from": src, "years": years}


def labels(ids, tax=None, lang="es"):
    """Display labels for skill ids (Spanish by default)."""
    tax = tax or load()
    by = {it["id"]: it for it in tax.skill_items}
    return [by[i].get(lang) or by[i].get("en") or i for i in ids if i in by]
