"""Search links to other job portals: "Busca también en otros portales".

radar never fetches these portals (their terms forbid automated access, so there are no counts either).
The links are built here from the visitor's own keyword and country and only open the portal's public
search page, exactly as a person would type it. If a portal changes its URL format, a link lands on that
portal's generic search page; test_portals.py pins the formats so a change here is deliberate.
"""
import re
import unicodedata
from urllib.parse import quote, quote_plus

import geo_es

# Country sites per portal (ISO-2 -> host). Only countries where the portal runs its own site.
COMPUTRABAJO = {cc: f"{cc.lower()}.computrabajo.com" for cc in (
    "AR", "BO", "CL", "CO", "CR", "DO", "EC", "SV", "GT", "HN", "MX", "NI", "PA", "PY", "PE", "UY", "VE")}
BUMERAN = {"PE": "www.bumeran.com.pe", "AR": "www.bumeran.com.ar", "MX": "www.bumeran.com.mx"}
INDEED = {cc: f"{cc.lower()}.indeed.com" for cc in (
    "AR", "BR", "CL", "CO", "CR", "EC", "MX", "PA", "PE", "UY", "VE", "ES")}
INDEED["US"] = "www.indeed.com"

MAX_Q = 80


def slug(text):
    """'Jefe de Mejora Continua' -> 'jefe-de-mejora-continua' (accents dropped, anything else a dash)."""
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")


def links(q, pais=None):
    """[(portal name, url)] for a keyword and an optional country (ISO-2). Empty without a usable keyword."""
    q = " ".join((q or "").split())[:MAX_Q]
    s = slug(q)
    if not s:
        return []
    out = []
    if pais in BUMERAN:
        out.append(("Bumeran", f"https://{BUMERAN[pais]}/empleos-busqueda-{s}.html"))
    if pais in COMPUTRABAJO:
        out.append(("Computrabajo", f"https://{COMPUTRABAJO[pais]}/trabajo-de-{s}"))
    if pais is None or pais in INDEED:
        out.append(("Indeed", f"https://{INDEED.get(pais, 'www.indeed.com')}/jobs?q={quote_plus(q)}"))
    loc = f"&location={quote(geo_es.COUNTRIES[pais])}" if pais in geo_es.COUNTRIES else ""
    out.append(("LinkedIn", f"https://www.linkedin.com/jobs/search/?keywords={quote(q)}{loc}"))
    return out


# Referral links: shown only when the search matches what the partner hires for, always labeled as referral
# on the page (truthful and transparent), with rel="sponsored". They never change the ranking of results.
# micro1 hires experts to train AI models (remote). Its listings are not read or copied (its terms forbid
# crawling the site); this is only a link to its own opportunities page.
MICRO1_URL = ("https://refer.micro1.ai/referral/jobs?referralCode=978bd560-5e67-43f4-abd9-23d76bf606fe"
              "&utm_source=referral&utm_medium=share&utm_campaign=job_referral")
MICRO1_WORDS = {
    "ia", "ai", "inteligencia-artificial", "artificial-intelligence", "machine-learning", "llm", "prompt",
    "datos", "data", "dato", "anotacion", "anotador", "etiquetado", "annotation", "annotator", "labeling",
    "python", "programador", "programadora", "developer", "desarrollador", "desarrolladora", "software",
    "ingeniero-de-software", "software-engineer", "redactor", "redactora", "redaccion", "writer", "writing",
    "editor", "editora", "traductor", "traductora", "traduccion", "translator", "linguista", "linguist",
    "idiomas", "ingles", "english", "matematico", "matematica", "matematicas", "math", "fisica", "physics",
    "quimica", "chemistry", "remoto", "remote", "freelance", "investigador", "investigadora", "research",
}


def referral_links(q):
    """[(name, url)] of labeled referral links that fit the keyword, or []."""
    s = slug(" ".join((q or "").split())[:MAX_Q])
    if not s:
        return []
    words = set(s.split("-"))
    words |= {"-".join(p) for p in zip(s.split("-"), s.split("-")[1:])}
    return [("micro1", MICRO1_URL)] if words & MICRO1_WORDS else []
