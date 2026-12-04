"""Data for the "Dónde te aceptan" globe prototype (?proto=1): where the jobs open to a country are located.

For a visitor country XX: take the visible jobs (open, seen within 72 h) that accept XX (same filter as the search,
queries.build_where), find each job's own location country from its location text (or, when the text
names no country, a short eligibility country list), and count jobs per location country.

Only numbers and ISO codes leave this module for JavaScript: [{cc, lat, lng, n}]. Job text never does.
Self-contained on purpose (no engine imports: another process edits engine code).
"""
import re
import threading
import time

import geo_es
import queries as Q

CACHE_SECONDS = 300
MAX_POINTS = 60

# Approximate country centroids (lat, lng), ISO 3166-1 alpha-2.
CENTROIDS = {
    "AR": (-38.4, -63.6), "BO": (-16.3, -63.6), "BR": (-14.2, -51.9), "CL": (-35.7, -71.5), "CO": (4.6, -74.3),
    "CR": (9.7, -83.8), "CU": (21.5, -77.8), "DO": (18.7, -70.2), "EC": (-1.8, -78.2), "SV": (13.8, -88.9),
    "GT": (15.8, -90.2), "HN": (15.2, -86.2), "MX": (23.6, -102.6), "NI": (12.9, -85.2), "PA": (8.5, -80.8),
    "PY": (-23.4, -58.4), "PE": (-9.2, -75.0), "PR": (18.2, -66.6), "UY": (-32.5, -55.8), "VE": (6.4, -66.6),
    "BZ": (17.2, -88.5), "GY": (4.9, -58.9), "SR": (3.9, -56.0), "HT": (19.0, -72.3), "JM": (18.1, -77.3),
    "TT": (10.7, -61.2), "BS": (25.0, -77.4), "BB": (13.2, -59.5),
    "US": (39.8, -98.6), "CA": (56.1, -106.3),
    "AT": (47.5, 14.6), "BE": (50.5, 4.5), "BG": (42.7, 25.5), "HR": (45.1, 15.2), "CY": (35.1, 33.4),
    "CZ": (49.8, 15.5), "DK": (56.3, 9.5), "EE": (58.6, 25.0), "FI": (61.9, 25.7), "FR": (46.2, 2.2),
    "DE": (51.2, 10.5), "GR": (39.1, 21.8), "HU": (47.2, 19.5), "IE": (53.4, -8.2), "IT": (41.9, 12.6),
    "LV": (56.9, 24.6), "LT": (55.2, 23.9), "LU": (49.8, 6.1), "MT": (35.9, 14.4), "NL": (52.1, 5.3),
    "PL": (51.9, 19.1), "PT": (39.4, -8.2), "RO": (45.9, 25.0), "SK": (48.7, 19.7), "SI": (46.2, 15.0),
    "ES": (40.5, -3.7), "SE": (60.1, 18.6), "GB": (55.4, -3.4), "CH": (46.8, 8.2), "NO": (60.5, 8.5),
    "IS": (64.9, -19.0), "UA": (48.4, 31.2), "RS": (44.0, 21.0), "TR": (39.0, 35.2), "GE": (42.3, 43.4),
    "AM": (40.1, 45.0), "AL": (41.2, 20.2), "BA": (43.9, 17.7), "MD": (47.4, 28.4), "ME": (42.7, 19.4),
    "MK": (41.6, 21.7), "BY": (53.7, 28.0), "AZ": (40.1, 47.6), "RU": (61.5, 105.3), "LI": (47.2, 9.6),
    "AE": (23.4, 53.8), "SA": (23.9, 45.1), "QA": (25.4, 51.2), "IL": (31.0, 34.9), "EG": (26.8, 30.8),
    "MA": (31.8, -7.1), "TN": (33.9, 9.5), "JO": (30.6, 36.2), "KW": (29.3, 47.5), "BH": (26.0, 50.6),
    "OM": (21.5, 55.9), "LB": (33.9, 35.9), "DZ": (28.0, 1.7), "IQ": (33.2, 43.7),
    "ZA": (-30.6, 22.9), "NG": (9.1, 8.7), "KE": (0.0, 37.9), "GH": (7.9, -1.0), "RW": (-1.9, 29.9),
    "ET": (9.1, 40.5), "UG": (1.4, 32.3), "TZ": (-6.4, 34.9), "SN": (14.5, -14.5), "CI": (7.5, -5.5),
    "CM": (7.4, 12.4), "ZW": (-19.0, 29.2), "ZM": (-13.1, 27.8),
    "IN": (20.6, 79.0), "PK": (30.4, 69.3), "BD": (23.7, 90.4), "LK": (7.9, 80.8), "SG": (1.35, 103.8),
    "MY": (4.2, 102.0), "ID": (-0.8, 113.9), "TH": (15.9, 101.0), "VN": (14.1, 108.3), "PH": (12.9, 121.8),
    "JP": (36.2, 138.3), "KR": (35.9, 127.8), "CN": (35.9, 104.2), "HK": (22.3, 114.2), "TW": (23.7, 121.0),
    "NP": (28.4, 84.1), "AU": (-25.3, 133.8), "NZ": (-40.9, 174.9),
}

# Spanish names for codes that geo_es does not list.
EXTRA_NAMES = {"BS": "Bahamas", "BB": "Barbados", "BY": "Bielorrusia", "AZ": "Azerbaiyán", "RU": "Rusia",
               "LI": "Liechtenstein", "KW": "Kuwait", "BH": "Baréin", "OM": "Omán", "LB": "Líbano", "DZ": "Argelia",
               "IQ": "Irak", "ET": "Etiopía", "UG": "Uganda", "TZ": "Tanzania", "SN": "Senegal",
               "CI": "Costa de Marfil", "CM": "Camerún", "ZW": "Zimbabue", "ZM": "Zambia", "NP": "Nepal"}

# Words in a job's location text that name a country (English and Spanish names, common aliases and the
# biggest job cities). "Georgia" is left out on purpose (US state or country).
_ALIASES = {
    "US": "united states|united states of america|usa|u\\.s\\.a\\.|u\\.s\\.|estados unidos|new york|nyc|san francisco|"
          "seattle|austin|boston|chicago|los angeles|denver|atlanta|miami|washington dc|bay area|silicon valley",
    "GB": "united kingdom|uk|england|scotland|wales|london|manchester|edinburgh|reino unido",
    "CA": "canada|canadá|toronto|vancouver|montreal|montréal|ottawa|calgary",
    "DE": "germany|deutschland|alemania|berlin|munich|münchen|hamburg|frankfurt|cologne|köln",
    "FR": "france|francia|paris|lyon",
    "NL": "netherlands|the netherlands|holland|países bajos|amsterdam|rotterdam|utrecht",
    "IE": "ireland|irlanda|dublin|cork",
    "ES": "spain|españa|madrid|barcelona|valencia|sevilla|seville|málaga|malaga",
    "PT": "portugal|lisbon|lisboa|porto",
    "IT": "italy|italia|milan|milano|rome|roma|turin|torino",
    "CH": "switzerland|suiza|zurich|zürich|geneva|genève|basel|lausanne",
    "SE": "sweden|suecia|stockholm|gothenburg",
    "DK": "denmark|dinamarca|copenhagen",
    "NO": "norway|noruega|oslo",
    "FI": "finland|finlandia|helsinki",
    "PL": "poland|polonia|warsaw|warszawa|krakow|kraków|wroclaw|wrocław",
    "CZ": "czech republic|czechia|chequia|prague|praha|brno",
    "AT": "austria|vienna|wien",
    "BE": "belgium|bélgica|brussels|antwerp",
    "IL": "israel|tel aviv|jerusalem|haifa",
    "AE": "united arab emirates|uae|emiratos árabes|dubai|abu dhabi",
    "IN": "india|bangalore|bengaluru|hyderabad|pune|mumbai|delhi|new delhi|gurgaon|gurugram|noida|chennai|kolkata",
    "SG": "singapore|singapur",
    "JP": "japan|japón|tokyo|osaka",
    "KR": "south korea|korea|corea del sur|seoul",
    "CN": "china|beijing|shanghai|shenzhen|guangzhou",
    "HK": "hong kong",
    "TW": "taiwan|taiwán|taipei",
    "AU": "australia|sydney|melbourne|brisbane|perth",
    "NZ": "new zealand|nueva zelanda|auckland|wellington",
    "BR": "brazil|brasil|são paulo|sao paulo|rio de janeiro|belo horizonte|curitiba|florianópolis",
    "MX": "mexico|méxico|mexico city|ciudad de méxico|cdmx|guadalajara|monterrey",
    "AR": "argentina|buenos aires|córdoba|cordoba|rosario",
    "CO": "colombia|bogotá|bogota|medellín|medellin|cali",
    "CL": "chile|santiago de chile",
    "PE": "peru|perú|lima",
    "UY": "uruguay|montevideo",
    "CR": "costa rica|san josé",
    "EC": "ecuador|quito|guayaquil",
    "PH": "philippines|filipinas|manila",
    "ZA": "south africa|sudáfrica|cape town|johannesburg",
    "NG": "nigeria|lagos",
    "KE": "kenya|kenia|nairobi",
    "EG": "egypt|egipto|cairo",
    "TR": "turkey|türkiye|turquía|istanbul",
    "UA": "ukraine|ucrania|kyiv|kiev|lviv",
    "RO": "romania|rumania|bucharest|cluj",
    "GR": "greece|grecia|athens",
    "HU": "hungary|hungría|budapest",
    "RU": "russia|rusia|moscow",
}


def _lexicon():
    """Plain lookup table: lower-case word sequence (1 to 4 words) -> ISO code."""
    table = {}
    for cc, alts in _ALIASES.items():
        for a in alts.split("|"):
            table.setdefault(a.replace("\\", ""), cc)
    for cc, nm in list(geo_es.COUNTRIES.items()) + list(EXTRA_NAMES.items()):
        table.setdefault(nm.lower().replace(".", ""), cc)
    table.pop("georgia", None)  # the US state far more often than the country
    table["tbilisi"] = "GE"
    return table


_TABLE = _lexicon()
_WORD = re.compile(r"[^\W\d_]+(?:\.[^\W\d_]+)*\.?")
_UPPER = re.compile(r"(?<![A-Za-z])(US|USA|UK)(?![A-Za-z])")
_US_STATE = re.compile(r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|"
                       r"NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b")


def location_countries(text):
    """ISO codes named in a location text (deduplicated, in order). Empty when it names none."""
    if not text:
        return []
    words = _WORD.findall(text.lower()[:600])
    out, i = [], 0
    while i < len(words):
        for k in (4, 3, 2, 1):  # longest match first: "united states" before "states"
            key = " ".join(words[i:i + k])
            cc = _TABLE.get(key) or _TABLE.get(key.rstrip("."))
            if cc:
                if cc not in out:
                    out.append(cc)
                i += k
                break
        else:
            i += 1
    for m in _UPPER.finditer(text):
        cc = "GB" if m.group(1) == "UK" else "US"
        if cc not in out:
            out.append(cc)
    if "US" not in out and _US_STATE.search(text):
        out.append("US")
    return [c for c in out if c in CENTROIDS]


def where_fast(pais, now=None):
    """Same rows as queries.build_where({'pais': pais}) (checked in tests), but matching the stored JSON
    text with LIKE instead of json_each, which is far faster on a big table. Codes come from fixed lists;
    every value is a ? parameter. Visibility: open and seen within 72 h (queries.visible_cutoff)."""
    regions = geo_es.regions_for(pais)
    fixed = [r for r in regions if r in ("LATAM", "EU", "NA")]
    country, params = "eligibility_countries LIKE ?", [Q.visible_cutoff(now)]
    ok = ["eligibility_scope = 'global'", country]
    params.append('%"' + pais + '"%')
    for r in regions:
        ok.append("eligibility_regions LIKE ?")
        params.append('%"' + r + '"%')
    review = [country]
    params.append('%"' + pais + '"%')
    for r in fixed:
        review.append("eligibility_regions LIKE ?")
        params.append('%"' + r + '"%')
    sql = ("is_open = 1 AND last_seen >= ? AND ((COALESCE(needs_review,0) = 0 AND (" + " OR ".join(ok) + ")) OR "
           "(needs_review = 1 AND (" + " OR ".join(review) + ")))")
    return sql, params

def name(cc):
    return geo_es.COUNTRIES.get(cc) or EXTRA_NAMES.get(cc) or cc


_cache, _lock = {}, threading.Lock()


def summary(con, pais, now=None):
    """{'total', 'countries', 'points': [{cc, lat, lng, n}], 'top': [(cc, name, n)]} for a visitor country.
    Cached for CACHE_SECONDS per country."""
    t = time.monotonic() if now is None else now
    with _lock:
        hit = _cache.get(pais)
        if hit and t - hit[0] < CACHE_SECONDS:
            return hit[1]
    where, params = where_fast(pais)
    rows = con.execute("SELECT location_raw, eligibility_countries, COUNT(*) FROM jobs WHERE " + where
                       + " GROUP BY 1, 2", params).fetchall()
    counts, total = {}, 0
    for loc, elig, n in rows:
        total += n
        ccs = location_countries(loc)
        if not ccs:
            listed = Q._jlist(elig)
            ccs = [c for c in listed if c in CENTROIDS] if 0 < len(listed) <= 3 else []
        for cc in ccs:
            counts[cc] = counts.get(cc, 0) + n
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    points = [{"cc": cc, "lat": CENTROIDS[cc][0], "lng": CENTROIDS[cc][1], "n": n} for cc, n in ranked[:MAX_POINTS]]
    data = {"total": total, "countries": len(ranked), "points": points,
            "top": [(cc, name(cc), n) for cc, n in ranked[:10]]}
    with _lock:
        if len(_cache) > 300:
            _cache.clear()
        _cache[pais] = (t, data)
    return data
