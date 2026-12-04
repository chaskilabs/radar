"""Place dictionary: countries (ISO-2), regions, US states, Canadian provinces, big cities.

parse_places(text, mode) finds places in a short string. It never executes anything:
job text is untrusted data and is only matched against fixed regexes.
"""
import re

# ISO-2: names and aliases (lowercase, matched case-insensitively with word boundaries).
_COUNTRIES = """
AF:afghanistan|AL:albania|DZ:algeria|AD:andorra|AO:angola|AG:antigua and barbuda|AR:argentina
AM:armenia|AU:australia|AT:austria;österreich|AZ:azerbaijan|BS:bahamas|BH:bahrain|BD:bangladesh
BB:barbados|BY:belarus|BE:belgium;belgique;belgie|BZ:belize|BJ:benin|BT:bhutan|BO:bolivia
BA:bosnia and herzegovina;bosnia|BW:botswana|BR:brazil;brasil|BN:brunei|BG:bulgaria
BF:burkina faso|BI:burundi|KH:cambodia|CM:cameroon|CA:canada|CV:cape verde;cabo verde
CF:central african republic|TD:chad|CL:chile|CN:china;mainland china;prc|CO:colombia
KM:comoros|CG:republic of the congo|CD:democratic republic of the congo;drc|CR:costa rica
CI:ivory coast;cote d'ivoire;côte d'ivoire|HR:croatia|CU:cuba|CY:cyprus|CZ:czech republic;czechia
DK:denmark|DJ:djibouti|DM:dominica|DO:dominican republic;república dominicana;republica dominicana
EC:ecuador|EG:egypt|SV:el salvador|GQ:equatorial guinea|ER:eritrea|EE:estonia|SZ:eswatini
ET:ethiopia|FJ:fiji|FI:finland|FR:france;francia|GA:gabon|GM:gambia|DE:germany;deutschland;alemania
GH:ghana|GR:greece|GD:grenada|GT:guatemala|GN:guinea|GW:guinea-bissau|GY:guyana|HT:haiti
HN:honduras|HK:hong kong|HU:hungary|IS:iceland|IN:india|ID:indonesia|IR:iran|IQ:iraq
IE:ireland;republic of ireland|IL:israel|IT:italy;italia|JM:jamaica|JP:japan;japón;japon|JO:jordan
KZ:kazakhstan|KE:kenya|KI:kiribati|KR:south korea;korea;republic of korea|KW:kuwait
KG:kyrgyzstan|LA:laos|LV:latvia|LB:lebanon|LS:lesotho|LR:liberia|LY:libya|LI:liechtenstein
LT:lithuania|LU:luxembourg|MO:macau;macao|MG:madagascar|MW:malawi|MY:malaysia|MV:maldives|ML:mali
MT:malta|MH:marshall islands|MR:mauritania|MU:mauritius|MX:mexico;méxico|MD:moldova|MC:monaco
MN:mongolia|ME:montenegro|MA:morocco|MZ:mozambique|MM:myanmar|NA:namibia|NP:nepal
NL:netherlands;the netherlands;holland;países bajos|NZ:new zealand|NI:nicaragua|NE:niger
NG:nigeria|MK:north macedonia;macedonia|NO:norway|OM:oman|PK:pakistan|PS:palestine|PA:panama;panamá
PG:papua new guinea|PY:paraguay|PE:peru;perú|PH:philippines|PL:poland;polska|PT:portugal
PR:puerto rico|QA:qatar|RO:romania|RU:russia;russian federation|RW:rwanda|KN:saint kitts and nevis
LC:saint lucia|VC:saint vincent and the grenadines|WS:samoa|SM:san marino|SA:saudi arabia;ksa
SN:senegal|RS:serbia|SC:seychelles|SL:sierra leone|SG:singapore|SK:slovakia|SI:slovenia
SB:solomon islands|SO:somalia|ZA:south africa|SS:south sudan|ES:spain;españa;espana|LK:sri lanka
SD:sudan|SR:suriname|SE:sweden;sverige|CH:switzerland;suiza|SY:syria|TW:taiwan|TJ:tajikistan
TZ:tanzania|TH:thailand|TL:timor-leste;east timor|TG:togo|TO:tonga|TT:trinidad and tobago
TN:tunisia|TR:turkey;türkiye;turkiye|TM:turkmenistan|UG:uganda|UA:ukraine
AE:united arab emirates|GB:united kingdom;great britain;england;scotland;wales;northern ireland;reino unido
US:united states;united states of america;estados unidos;america|UY:uruguay|UZ:uzbekistan
VU:vanuatu|VE:venezuela|VN:vietnam;viet nam|YE:yemen|ZM:zambia|ZW:zimbabwe|BM:bermuda
KY:cayman islands|CW:curacao;curaçao|AW:aruba|GE:republic of georgia
"""

US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california",
    "CO": "colorado", "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia",
    "HI": "hawaii", "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas",
    "KY": "kentucky", "LA": "louisiana", "ME": "maine", "MD": "maryland", "MA": "massachusetts",
    "MI": "michigan", "MN": "minnesota", "MS": "mississippi", "MO": "missouri", "MT": "montana",
    "NE": "nebraska", "NV": "nevada", "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico",
    "NY": "new york", "NC": "north carolina", "ND": "north dakota", "OH": "ohio", "OK": "oklahoma",
    "OR": "oregon", "PA": "pennsylvania", "RI": "rhode island", "SC": "south carolina",
    "SD": "south dakota", "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont",
    "VA": "virginia", "WA": "washington", "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming",
    "DC": "district of columbia",
}
CA_PROVINCES = {
    "AB": "alberta", "BC": "british columbia", "MB": "manitoba", "NB": "new brunswick",
    "NL": "newfoundland", "NS": "nova scotia", "ON": "ontario", "QC": "quebec",
    "SK": "saskatchewan", "YT": "yukon", "NT": "northwest territories", "NU": "nunavut",
    "PEI": "prince edward island",
}

# City -> ISO-2. Only cities common on tech job boards; extend as needed.
_CITIES = """
US:san francisco;sf;sf bay area;bay area;san francisco bay area;new york city;nyc;manhattan;brooklyn;seattle;austin;boston;chicago;los angeles;denver;atlanta;miami;palo alto;mountain view;menlo park;sunnyvale;san jose;san mateo;redwood city;oakland;berkeley;san diego;portland;philadelphia;pittsburgh;dallas;houston;phoenix;salt lake city;boulder;raleigh;durham;nashville;minneapolis;detroit;columbus;cambridge, ma;somerville;washington dc;washington, d.c.;arlington;baltimore;las vegas;orlando;tampa;charlotte;st. louis;kansas city;san antonio;irvine;santa monica;santa clara;cupertino;provo;lehi;ann arbor;madison;new haven;hoboken;jersey city;stamford
CA:toronto;vancouver;montreal;montréal;ottawa;calgary;waterloo;kitchener;edmonton;victoria
GB:london;manchester;edinburgh;bristol;cambridge, uk;oxford;glasgow;belfast;leeds;birmingham, uk
IE:dublin;cork;galway
DE:berlin;munich;münchen;hamburg;frankfurt;cologne;köln;stuttgart;düsseldorf;dusseldorf;leipzig;bremen;bielefeld
FR:paris;lyon;marseille;toulouse;nantes;bordeaux
NL:amsterdam;rotterdam;utrecht;the hague;eindhoven
ES:madrid;barcelona;valencia;seville;sevilla;málaga;malaga
PT:lisbon;lisboa;porto
IT:milan;milano;rome;roma;turin;torino
CH:zurich;zürich;geneva;lausanne;basel;zug
AT:vienna;wien
BE:brussels;antwerp
DK:copenhagen
SE:stockholm;gothenburg;malmö
NO:oslo
FI:helsinki
PL:warsaw;krakow;kraków;wroclaw;wrocław;gdansk
CZ:prague;brno
RO:bucharest;cluj-napoca;cluj
HU:budapest
GR:athens
EE:tallinn
LT:vilnius
LV:riga
UA:kyiv;kiev;lviv
RS:belgrade
BG:sofia
TR:istanbul;ankara
IL:tel aviv;tel aviv-yafo;jerusalem;haifa;herzliya
AE:dubai;abu dhabi
SA:riyadh
EG:cairo
NG:lagos;abuja
KE:nairobi
ZA:cape town;johannesburg
IN:bangalore;bengaluru;hyderabad;pune;mumbai;delhi;new delhi;gurgaon;gurugram;noida;chennai;kolkata;ahmedabad
SG:singapore
JP:tokyo;osaka
KR:seoul
CN:shanghai;beijing;shenzhen;hangzhou
HK:hong kong
TW:taipei
AU:sydney;melbourne;brisbane;perth;canberra
NZ:auckland;wellington
PH:manila;makati
VN:ho chi minh city;hanoi
ID:jakarta
MY:kuala lumpur
TH:bangkok
PK:karachi;lahore
MX:mexico city;ciudad de méxico;ciudad de mexico;cdmx;guadalajara;monterrey
BR:são paulo;sao paulo;rio de janeiro;belo horizonte;florianópolis;florianopolis;curitiba;porto alegre
AR:buenos aires;córdoba;cordoba;rosario
CO:bogotá;bogota;medellín;medellin;cali
PE:lima;arequipa
CL:santiago
UY:montevideo
CR:san josé, costa rica;san jose, costa rica
EC:quito;guayaquil
GE:tbilisi
"""

# Region tokens. NA = United States + Canada (Mexico only if stated). AMER = ambiguous.
REGION_WORDS = [
    ("latin america", "LATAM"), ("latinoamérica", "LATAM"), ("latinoamerica", "LATAM"),
    ("américa latina", "LATAM"), ("america latina", "LATAM"), ("latam", "LATAM"), ("lat am", "LATAM"),
    ("south america", "LATAM"), ("central america", "LATAM"), ("sudamérica", "LATAM"),
    ("sudamerica", "LATAM"), ("centroamérica", "LATAM"), ("centroamerica", "LATAM"),
    ("north america", "NA"), ("namer", "NA"), ("norteamérica", "NA"),
    ("the americas", "AMER"), ("americas", "AMER"), ("amer", "AMER"), ("américas", "AMER"),
    ("european union", "EU"), ("europe", "EU"), ("european", "EU"), ("europa", "EU"),
    ("emea", "EMEA"), ("apac", "APAC"), ("asia pacific", "APAC"), ("asia-pacific", "APAC"),
    ("asia", "APAC"), ("oceania", "APAC"), ("mena", "MENA"), ("middle east", "MENA"),
    ("africa", "AFRICA"),
]
# Region tokens that expand to a fixed list of countries.
GROUP_WORDS = {
    "dach": ["DE", "AT", "CH"], "nordics": ["SE", "NO", "DK", "FI", "IS"],
    "nordic countries": ["SE", "NO", "DK", "FI", "IS"], "benelux": ["BE", "NL", "LU"],
    "anz": ["AU", "NZ"], "uk & ireland": ["GB", "IE"], "uk&i": ["GB", "IE"],
}
GLOBAL_WORDS = ["anywhere in the world", "worldwide", "world wide", "world-wide", "globally",
                "global", "anywhere", "international", "cualquier parte del mundo", "todo el mundo"]

LATAM = set("AR BO BR CL CO CR CU DO EC SV GT HN MX NI PA PY PE PR UY VE BZ GY SR HT JM TT".split())
EU = set("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE".split())
EUROPE = EU | set("GB CH NO IS LI UA RS ME MK AL BA MD BY GE AM AZ TR".split())
REGION_MEMBERS = {"LATAM": LATAM, "EU": EUROPE, "NA": {"US", "CA"}}
# Query time only (classify.eligible_for, mirrored by web/geo_es.py): broad regions a confirmed
# (needs_review=0) job may be shown for. AMER is absent on purpose: "Americas" is ambiguous (US-only
# sales territories are often called AMER) and never stands for LATAM or a country list.
MENA = set("AE SA QA KW BH OM JO LB IL EG MA TN DZ IQ LY YE PS SY".split())
AFRICA = set("ZA NG KE GH EG MA TN DZ ET UG RW TZ SN CI CM ZW ZM".split())
APAC = set("AU NZ JP KR CN HK TW SG MY ID TH VN PH IN PK BD LK NP".split())
QUERY_REGION_MEMBERS = dict(REGION_MEMBERS, EMEA=EUROPE | MENA | AFRICA, MENA=MENA, AFRICA=AFRICA, APAC=APAC)

# Case-sensitive codes (only meaningful in upper case).
_CODE_WORDS = {
    "USA": "US", "U.S.A.": "US", "U.S.A": "US", "U.S.": "US", "US": "US", "UK": "GB", "U.K.": "GB",
    "UAE": "AE", "EU": "@EU", "NA": "@NA", "AMER": "@AMER", "NAMER": "@NA", "EMEA": "@EMEA",
    "APAC": "@APAC", "LATAM": "@LATAM", "LatAm": "@LATAM", "ANZ": "#anz",
}


def _build():
    phrases = {}  # lowercase phrase -> token ("CC" country, "@REG" region, "#GROUP", "*" global)
    for line in _COUNTRIES.split("|") if False else re.split(r"[|\n]", _COUNTRIES):
        line = line.strip()
        if not line:
            continue
        code, names = line.split(":", 1)
        for n in names.split(";"):
            phrases[n.strip()] = code
    for code, name in US_STATES.items():
        phrases[name] = "US"
    for code, name in CA_PROVINCES.items():
        phrases[name] = "CA"
    for line in _CITIES.strip().splitlines():
        code, names = line.split(":", 1)
        for n in names.split(";"):
            phrases.setdefault(n.strip(), code)
    for w, r in REGION_WORDS:
        phrases[w] = "@" + r
    for w in GROUP_WORDS:
        phrases[w] = "#" + w
    for w in GLOBAL_WORDS:
        phrases[w] = "*"
    keys = sorted(phrases, key=len, reverse=True)
    rx = re.compile(r"(?<![\w])(" + "|".join(re.escape(k) for k in keys) + r")(?![\w])", re.I)
    codes = sorted(_CODE_WORDS, key=len, reverse=True)
    code_rx = re.compile(r"(?<![\w.])(" + "|".join(re.escape(k) for k in codes) + r")(?![\w])")
    return phrases, rx, code_rx


PHRASES, _RX, _CODE_RX = _build()
# ", CA" style state/province suffix -> country. PE is skipped (Peru vs Prince Edward Island).
_STATE_RX = re.compile(r",\s*(" + "|".join(sorted(set(US_STATES) | (set(CA_PROVINCES) - {"PEI"}))) + r")\b(?![\w.])")
_STATE_AFTER_RX = re.compile(_STATE_RX.pattern)
# "Remote (BR)", "(ES)" style ISO code in parentheses, location strings only.
_PAREN_CODE_RX = re.compile(r"\((?:remote[ ,-]*)?([A-Z]{2})\)")
_ISO = {v for v in PHRASES.values() if len(v) == 2}
ISO2 = _ISO
_DESC_SKIP_WORDS = {"global", "globally", "international", "anywhere", "america", "european", "asia", "africa"}


def parse_places(text, mode="loc"):
    """Find places in a short string.

    Returns dict: countries (set ISO-2), regions (set), is_global (bool), ambiguous (bool),
    hits (list of matched substrings, exact text).
    mode="desc" ignores bare generic words (global, anywhere, america) that appear in prose.
    """
    out = {"countries": set(), "regions": set(), "is_global": False, "ambiguous": False, "hits": [],
           "latam_list": False}
    if not text:
        return out
    # "LATAM (Brazil, Mexico)": the listed countries are the real scope
    out["latam_list"] = bool(_LATAM_LIST_RX.search(text))
    masked = list(text)
    for m in _RX.finditer(text):
        word = m.group(1)
        tok = PHRASES.get(word.lower())
        if tok is None:
            continue
        if mode == "desc" and (word.lower() in _DESC_SKIP_WORDS):
            continue
        # "Georgia" maps to the US state; the country only as "Republic of Georgia" or Tbilisi.
        if mode == "loc" and len(tok) == 2 and tok.isalpha():
            st = _STATE_AFTER_RX.match(text, m.end())
            if st and st.group(1) != tok:
                continue  # "Lebanon, NH", "Paris, TX": a city in a state, not the country
        _apply(out, tok)
        out["hits"].append(word)
        for i in range(m.start(), m.end()):
            masked[i] = " "
    rest = "".join(masked)
    for m in _CODE_RX.finditer(rest):
        word = m.group(1)
        if mode == "desc" and word in ("NA", "AMER"):
            continue
        _apply(out, _CODE_WORDS[word])
        out["hits"].append(word)
    if mode == "loc":
        for m in _STATE_RX.finditer(rest):
            ab = m.group(1)
            if ab in out["countries"]:  # "Berlin, DE": DE is the country already found, not Delaware
                continue
            out["countries"].add("US" if ab in US_STATES else "CA")
            out["hits"].append(m.group(0).strip(", "))
        for m in _PAREN_CODE_RX.finditer(rest):
            c = m.group(1)
            if c in _ISO and c not in ("CA",):  # "(CA)" is usually California
                out["countries"].add(c)
                out["hits"].append(m.group(0))
    return out


def _apply(out, tok):
    if tok == "*":
        out["is_global"] = True
    elif tok.startswith("@"):
        r = tok[1:]
        if r == "AMER":
            out["ambiguous"] = True
        out["regions"].add(r)
    elif tok.startswith("#"):
        key = tok[1:].lower()
        out["countries"].update(GROUP_WORDS.get(key, []))
    else:
        out["countries"].add(tok)


_LATAM_LIST_RX = re.compile(r"\b(?:latam|latin america)\s*[(:]", re.I)


def has_info(p):
    return bool(p["is_global"] or p["countries"] or p["regions"])
