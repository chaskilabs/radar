"""Rule-based eligibility: who can apply, from location strings + title + description.

Job text is untrusted data. This module only runs fixed regexes over it and copies exact
substrings as evidence; nothing in the text is ever followed or executed.

Output (dict):
  workplace            remote|hybrid|onsite|unknown (inferred only if the source gave none)
  eligibility_scope    global|countries|regions|unknown
  eligibility_countries sorted ISO-2 list
  eligibility_regions  sorted list (LATAM, EU, NA, EMEA, APAC, AMER, MENA, AFRICA)
  timezones            text or None
  evidence             exact quote(s) from the posting, joined by " || "
  needs_review         True when the rules could not decide
"""
import re

import geo

EVIDENCE_CAP = 300

# --- description triggers (English + Spanish). The place list is read from the text after them.
_TRIGGERS = [
    r"\b(?:must|should|will need to|need to|needs to|required to|are required to|have to)\s+(?:be\s+)?"
    r"(?:currently\s+|physically\s+|permanently\s+|legally\s+)?(?:reside|residing|resident|residents|live|living|"
    r"based|located|situated)\s+(?:in|within)\b",
    r"\b(?:authori[sz]ed|eligible|legally (?:able|permitted|allowed|authori[sz]ed)|permitted|able)\s+to\s+"
    r"(?:legally\s+)?(?:live and\s+)?work\s+(?:in|within)\b",
    r"\b(?:work|employment)\s+authori[sz]ation\s+(?:in|for)\b",
    r"\b(?:open|available|limited|restricted)\s+(?:only\s+)?to\s+(?:candidates|applicants|people|individuals|"
    r"those|residents|talent)\s+(?:who\s+(?:are|live|reside)\s+)?(?:currently\s+)?(?:based\s+|located\s+|"
    r"residing\s+|living\s+)?(?:in|within|of|across)\b",
    r"\b(?:candidates|applicants)\s+(?:must|should|need to)\s+be\s+(?:a\s+)?(?:legal\s+)?(?:residents?|citizens?)\s+of\b",
    r"\b(?:candidates|applicants)\s+(?:currently\s+)?(?:based|located|residing|living)\s+(?:in|within)\b",
    r"\byou(?:'re|’re| are)\s+(?:currently\s+)?(?:based|located|living|residing)?\s*in\s+(?=the\s+americas)",
    r"\byou(?:'re|’re| are)\s+(?:currently\s+)?(?:based|located|living|residing)\s+(?:in|within)\b",
    r"\b(?:we\s+(?:can|are able to)\s+(?:only\s+)?hire|we(?:'re|’re| are)\s+(?:only\s+)?hiring|"
    r"can only (?:hire|employ|consider)[^.\n]{0,30}?)\s+(?:candidates\s+|people\s+)?(?:in|from)\b",
    r"\b(?:unable|not able|cannot|can't|can’t|won't|will not|do not|don't|not)\s+(?:to\s+)?(?:consider|hire|accept|"
    r"employ|open to)[^.\n]{0,60}?\boutside\s+(?:of\s+)?",
    r"\b(?:fully\s+|100%\s+)?remote\s+(?:position\s+|role\s+|opportunity\s+)?(?:within|across|from)\s+(?:the\s+)?",
    r"\b(?:remote|open)\s+(?:to|for)\s+(?:candidates\s+|anyone\s+)?(?:in|across|within)\b",
    r"\b(?:debe[sn]?|deber[aá]s?|deben)\s+(?:residir|vivir|estar\s+(?:radicad[oa]s?|ubicad[oa]s?|basad[oa]s?))\s+en\b",
    r"\b(?:residir|resida[ns]?|radicad[oa]s?|ubicad[oa]s?)\s+en\b",
]
_TRIG_RX = re.compile("|".join("(?:%s)" % t for t in _TRIGGERS), re.I)

_GLOBAL_RX = re.compile(
    r"\b(?:work|live|located|based|reside|hire|hiring|candidates|apply)\w*\s+(?:from\s+)?(?:anywhere|everywhere)\b"
    r"(?:\s+in\s+the\s+world)?|\banywhere\s+in\s+the\s+world\b|\b(?:hire|hiring|recruit\w*)\s+(?:globally|worldwide)\b"
    r"|\bfully\s+remote[^.\n]{0,40}?\b(?:worldwide|any country|anywhere)\b|\bremote[- ]first,?\s+(?:global|worldwide)\b"
    r"|\bdesde\s+cualquier\s+(?:parte|lugar)(?:\s+del\s+mundo)?\b|\bcualquier\s+parte\s+del\s+mundo\b",
    re.I)

# "anywhere in the world" counts as global only when the clause is about the candidate or the role.
# Company boilerplate ("powering businesses all over the world", "start a business from anywhere")
# never makes a job global.
_CAND_RX = re.compile(
    r"\byou\b|\byour\b|\bcandidates?\b|\bapplicants?\b|\bteam ?members?\b|\bemployees?\b|\bstaff\b"
    r"|\bthis (?:role|position|job)\b|\bthe (?:role|position|job)\b|\bwe (?:can )?hire\b|\bhiring\b"
    r"|\bour team\b|\bteammates?\b|\bpuedes\b|\bcandidat[oa]s?\b", re.I)
_COMPANY_RX = re.compile(
    r"\b(?:compan(?:y|ies)|business(?:es)?|customers?|clients?|users?|founders?|merchants?|partners?"
    r"|organi[sz]ations?|brands?|platform|developers|creators|sellers|empresas?|clientes)\b", re.I)
_SELF_SCOPED_RX = re.compile(r"^(?:work|live|located|based|reside|hire|hiring|candidates|apply)", re.I)
# Location strings that carry no place: treated as empty.
PLACEHOLDER_LOCS = {"n/a", "na", "n.a.", "none", "location", "locations", "tbd", "tba", "-", "--", "null",
                    "unknown", "not specified", "see description"}


def _candidate_scoped(text, a, b):
    """True if the global phrase at text[a:b] is about who can apply, not about the company."""
    s, _ = _sentence_bounds(text, a, b)
    before = text[s:a]
    if _SELF_SCOPED_RX.match(text[a:b]):  # "work from anywhere", "hire anywhere", "based anywhere"
        return not (_COMPANY_RX.search(before[-80:]) and not _CAND_RX.search(before))
    return bool(_CAND_RX.search(text[s:b])) or bool(_CAND_RX.search(text[b:b + 60]))


_END_RX = re.compile(r"(?<![A-Z])[.;!?](?=\s|$)|\n")
_START_RX = re.compile(r"(?<![A-Z])[.;!?](?=\s)|\n")

_TZ_CTX = re.compile(r"time ?zones?|timezone|overlap|working hours|business hours|\bhours\b", re.I)
_TZ_RX = re.compile(
    r"\b(?:UTC|GMT)\s?[+\-−]\s?\d{1,2}(?::\d{2})?(?:\s*(?:to|-|–|and)\s*(?:UTC|GMT)?\s?[+\-−]\s?\d{1,2}(?::\d{2})?)?"
    r"|\b(?:PST|PDT|PT|EST|EDT|ET|CST|CDT|MST|MDT|CET|CEST|BST|GMT|IST|AEST|AEDT|JST|SGT|BRT|ART|EAT|WAT|SAST)\b"
    r"|\b(?:Pacific|Eastern|Central|Mountain|European|US|U\.S\.|EU|Americas|LATAM|APAC|EMEA|Brazil|India)"
    r"\s*(?:/\s*\w+\s*)?(?:Standard\s+)?(?:time\s?zones?|Time(?:\s?zones?)?)\b")


def _sentence_bounds(text, a, b):
    s = 0
    for m in _START_RX.finditer(text, max(0, a - 300), a):
        s = m.end()
    if s == 0 and a > 300:
        s = a - 300
    m = _END_RX.search(text, b)
    e = m.start() + 1 if m else len(text)
    return s, min(e, b + 220)


def _tail(text, b):
    m = _END_RX.search(text, b)
    e = m.start() if m else len(text)
    return text[b:min(e, b + 180)]


def _quote(text, a, b):
    s, e = _sentence_bounds(text, a, b)
    q = text[s:e].strip()
    return q[:EVIDENCE_CAP]


def desc_signals(text):
    """Return dict(is_global, countries, regions, ambiguous, quotes) from the description."""
    out = {"is_global": False, "countries": set(), "regions": set(), "ambiguous": False, "quotes": []}
    if not text:
        return out
    restricted = False
    for m in _TRIG_RX.finditer(text):
        tail = _tail(text, m.end())
        p = geo.parse_places(tail, mode="desc")
        if "americas" in tail.lower()[:20]:
            p["regions"].add("AMER")
            p["ambiguous"] = True
        if not (p["countries"] or p["regions"]):
            continue
        restricted = True
        out["countries"] |= p["countries"]
        out["regions"] |= p["regions"]
        out["ambiguous"] = out["ambiguous"] or p["ambiguous"]
        q = _quote(text, m.start(), m.end())
        if q not in out["quotes"]:
            out["quotes"].append(q)
        if len(out["quotes"]) >= 3:
            break
    if not restricted:
        for m in _GLOBAL_RX.finditer(text):
            if not _candidate_scoped(text, m.start(), m.end()):
                continue
            tail = _tail(text, m.end())[:60]
            p = geo.parse_places(tail, mode="desc")
            q = _quote(text, m.start(), m.end())
            if p["countries"] or p["regions"]:  # "work from anywhere in the US"
                out["countries"] |= p["countries"]
                out["regions"] |= p["regions"]
            else:
                out["is_global"] = True
            out["quotes"].append(q)
            break
    return out


def timezones(*texts):
    found = []
    for t in texts:
        if not t:
            continue
        for m in _TZ_RX.finditer(t):
            s, e = max(0, m.start() - 120), m.end() + 120
            if not _TZ_CTX.search(t[s:e]) and "time" not in m.group(0).lower():
                continue
            v = m.group(0).strip()
            if v not in found:
                found.append(v)
            if len(found) >= 6:
                break
    return ", ".join(found)[:200] or None


def infer_workplace(locations, title, text):
    blob = " ".join(x for x in locations if x).lower()
    t = (title or "").lower()
    if "hybrid" in blob or "hybrid" in t:
        return "hybrid"
    if "remote" in blob or re.search(r"\bremote\b", t):
        return "remote"
    d = (text or "")[:6000].lower()
    if re.search(r"\b(this|the) (role|position|job) is (a )?(fully |100% )?remote\b|\bfully remote (role|position)\b", d):
        return "remote"
    if re.search(r"\bhybrid\b", d):
        return "hybrid"
    if re.search(r"\b(on-site|onsite|in-office|in office|in-person|in person)\b", d) and blob:
        return "onsite"
    return "unknown"


def _scope(countries, regions, is_global):
    if is_global and not countries and not regions:
        return "global"
    if regions - {"NA"}:
        return "regions"
    if countries:
        return "countries"
    return "unknown"


def _normalize(p):
    """Apply region rules: North America = US+CA (+MX only if stated); LATAM with explicit
    LATAM countries = those countries."""
    c, r = set(p["countries"]), set(p["regions"])
    if "NA" in r:
        c |= {"US", "CA"}
    if "LATAM" in r and c and c <= geo.LATAM and p.get("latam_list"):
        r.discard("LATAM")
    return c, r


# Title chunks: split on separators. A plain hyphen splits only when spaced ("Engineer - Lima"), so
# "Cluj-Napoca" or "Non-U.S." stay whole.
_TITLE_SPLIT_RX = re.compile(r"\s+[-–—]+\s*|\s*[-–—]+\s+|[–—,(|/)\[\]:;•·]")
_TITLE_FILLER_RX = re.compile(
    r"\b(?:remote|remoto|remota|hybrid|h[ií]brido|on-?site|in[- ]office|office|home|based|only|fully|in|the|or|and|y|o"
    r"|work from|wfh)\b|100%|[&+.%'’]", re.I)


# "... - Little Rock, AR", "... Greater Phoenix, AZ (Starting Summer 2027)": a title that ends in
# ", <state code>" names a US state or Canadian province. Codes that are also degrees or a country
# code (MD, PA, MA, ME, DE) are skipped.
_TITLE_STATE_RX = re.compile(r",\s*([A-Z]{2})\s*(?:\([^)]*\))?\s*$")
_TITLE_STATE_SKIP = {"MD", "PA", "MA", "ME", "DE"}


def _title_places(title):
    """Countries a job title names as a location, and the chunks that named them.

    A word in a title describes the job's scope ("Global Portfolio Manager", "Americas Partner
    Sales", "LATAM Controller"), not who can apply. So a title never yields global or a region.
    It yields a country only from a chunk that is nothing but a place plus remote/hybrid words:
    "(Remote, Peru)", "- Lima", ", UK". "Brazil Country Manager" or "European Cybersecurity" do not count.
    """
    countries, chunks = set(), []
    for seg in _TITLE_SPLIT_RX.split(title or ""):
        seg = (seg or "").strip()
        if not seg:
            continue
        p = geo.parse_places(seg, "loc")
        if not p["countries"]:
            continue
        rest = seg
        for h in sorted(p["hits"], key=len, reverse=True):
            rest = rest.replace(h, " ")
        rest = _TITLE_FILLER_RX.sub(" ", rest)
        if re.search(r"\w", rest):
            continue  # the chunk says more than a place: the place is part of the job's name
        countries |= p["countries"]
        chunks.append(seg)
    m = _TITLE_STATE_RX.search(title or "")
    if m and m.group(1) not in _TITLE_STATE_SKIP:
        st = m.group(1)
        if st in geo.US_STATES or st in geo.CA_PROVINCES:
            countries.add("US" if st in geo.US_STATES else "CA")
            chunks.append(m.group(0).strip(", "))
    return countries, chunks


def _title_L(countries):
    return {"countries": set(countries), "regions": set(), "is_global": False, "ambiguous": False,
            "hits": [], "latam_list": False}


def _allowed(lc, lr):
    allowed = set(lc)
    for reg in lr:
        allowed |= geo.REGION_MEMBERS.get(reg, set())
    return allowed


def _compatible(lc, lr, dc, dr):
    """True if the description's places fit inside what the location strings allow."""
    if dc - _allowed(lc, lr):
        return False
    for reg in dr - lr:  # "authorized to work in the EU" fits a Milan office
        members = geo.REGION_MEMBERS.get(reg, set())
        if not (members & lc):
            return False
    return True


def classify(workplace=None, locations=(), title="", description="", country_hints=(), anchor_only=False):
    locations = [x for x in (locations or []) if x and x.strip() and x.strip().lower() not in PLACEHOLDER_LOCS]
    wp = workplace if workplace in ("remote", "hybrid", "onsite") else infer_workplace(locations, title, description)
    res = {"workplace": wp, "eligibility_scope": "unknown", "eligibility_countries": [],
           "eligibility_regions": [], "timezones": timezones(" | ".join(locations), title, description),
           "evidence": None, "needs_review": True}

    loc_text = " | ".join(locations)
    L = geo.parse_places(loc_text, "loc")
    loc_quote = loc_text if geo.has_info(L) else None
    # Title: countries only, never global or a region (see _title_places). Weak evidence on its own.
    title_src = False
    tc, _ = _title_places(title)
    if tc and geo.has_info(L) and tc <= _normalize(L)[0]:
        pass  # the location string already says it: the title adds nothing
    elif tc and wp == "remote" and re.search(r"\bremot[eo]\b", title or "", re.I):
        # "Sales Manager (Remote, Peru)" with an office city listed: the title says who can apply.
        L, loc_quote, title_src = _title_L(tc), title, True
    elif tc and not geo.has_info(L) and (wp == "remote" or anchor_only or not locations):
        L, loc_quote, title_src = _title_L(tc), title, True
    anchor = False
    if not geo.has_info(L) and country_hints:
        L = {"countries": set(country_hints), "regions": set(), "is_global": False, "ambiguous": False, "hits": []}
        loc_quote, anchor = (loc_text or None), True
    if anchor_only and not loc_quote:
        anchor = True

    D = desc_signals(description)
    d_info = D["is_global"] or D["countries"] or D["regions"]
    lc, lr = _normalize(L)
    dc, dr = _normalize(D)
    quotes = [q for q in [loc_quote] if q] + D["quotes"]
    review = False

    if d_info and (not geo.has_info(L) or anchor or L["ambiguous"] or (L["is_global"] and not lc and not lr)):
        # The description decides: location was empty, a bare anchor, AMER/Americas, or global.
        if D["is_global"] and not dc and not dr:
            c, r, g = set(), set(), True
        else:
            c, r, g = dc, dr, False
        review = bool(D["ambiguous"])
    elif geo.has_info(L) and not L["ambiguous"] and not anchor:
        c, r, g = lc, lr, L["is_global"]
        if d_info:
            if D["is_global"] and not dc and not dr:
                # "work from anywhere" in prose is usually company boilerplate ("help founders run a
                # company from anywhere in the world"); a concrete location string wins.
                pass
            elif "NA" in lr and dc - _allowed(lc, lr) == {"MX"} and _compatible(lc | {"MX"}, lr, dc, dr):
                c = lc | {"MX"}  # North America includes Mexico only when the text says so
            elif not _compatible(lc, lr, dc, dr) and not g:
                review = True
            elif g:
                c, r, g = dc, dr, False  # global string narrowed by "must reside in X"
    elif L["ambiguous"]:
        c, r, g = lc, lr, False
        review = True
    elif anchor:
        c, r, g = lc, lr, False
        review = wp == "remote"
    else:
        c, r, g = set(), set(), False
        review = True

    if title_src and not review:
        # A title alone is weak: confirmed only by the description or by the ATS country field.
        confirmed = (bool(dc or dr) and _compatible(lc, lr, dc, dr)) or bool(set(country_hints or ()) & lc)
        review = not confirmed
    if "AMER" in r:
        review = True  # Americas/AMER has no fixed member list: never LATAM, never a country list

    scope = _scope(c, r, g)
    res.update({
        "eligibility_scope": scope,
        "eligibility_countries": sorted(c),
        "eligibility_regions": sorted(r),
        "evidence": " || ".join(dict.fromkeys(quotes))[:1000] or None,
        "needs_review": bool(review or scope == "unknown"),
    })
    return res


def eligible_for(job, country):
    """Query-time rule: may this job be shown as open to candidates in `country` (ISO-2)?

    job: dict with eligibility_scope, eligibility_countries, eligibility_regions (lists or JSON
    strings) and needs_review. web/queries.py (the "pais" filter) mirrors this rule in SQL.
    - needs_review=0: global, the country is listed, or a stored region contains it
      (geo.QUERY_REGION_MEMBERS: LATAM, EU, NA, EMEA, MENA, AFRICA, APAC). AMER never qualifies.
    - needs_review=1: only the country listed, or a stored region with a fixed member list
      (LATAM, EU, NA). Never global, never AMER/EMEA/APAC.
    Stored fields are used, not a re-parse of `evidence`: evidence can be a job title, and a word
    in a title ("LATAM Controller") is not a place anyone may apply from.
    """
    import json
    cc = (country or "").upper()
    if not cc:
        return False

    def lst(v):
        return json.loads(v) if isinstance(v, str) else list(v or [])

    countries = lst(job.get("eligibility_countries"))
    regions = lst(job.get("eligibility_regions"))
    if job.get("needs_review"):
        return cc in countries or any(cc in geo.REGION_MEMBERS.get(r, set()) for r in regions)
    if job.get("eligibility_scope") == "global":
        return True
    return cc in countries or any(cc in geo.QUERY_REGION_MEMBERS.get(r, set()) for r in regions)
