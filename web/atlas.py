"""Tema "atlas": every country or region gets a public-domain landscape painting.

Images live in static/atlas/ with a content hash in every file name (made by the dev-only pipeline in
tools/: atlas_download.py fetches the museum files, atlas_pipeline.py crops and encodes them, atlas_fonts.py
copies the fonts; Pillow is needed only there, never on the server). manifest.json lists, per painting, the exported widths and file names
of a WIDE crop (2:1, desktop) and a TALL crop (4:5, phones) in AVIF, WebP and JPEG.

To change which painting a country shows, edit ART below. Nothing else needs to change.
"""
import json
import os

import geo_es

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_URL = "/static/atlas/"

# ---------------------------------------------------------------- which painting goes where
# Keys are ISO-2 country codes or a group name. A country code wins over its group.
# Groups: HOME (no country chosen), LATAM, EUROPE, NORTH_AMERICA, MIDDLE_EAST, ASIA, OCEANIA, WORLD (fallback).
ART = {
    "HOME": "kensett-lake-george",
    "PE": "church-heart-andes",
    "ES": "greco-toledo",
    "MX": "church-cotopaxi",
    "CU": "homer-nassau", "DO": "homer-nassau", "PR": "homer-nassau", "JM": "homer-nassau", "BS": "homer-nassau",
    "HT": "homer-nassau", "TT": "homer-nassau", "BB": "homer-nassau",
    "CN": "qu-ding-summer", "HK": "qu-ding-summer", "TW": "qu-ding-summer",
    "LATAM": "church-cotopaxi",
    "EUROPE": "gifford-tivoli",
    "NORTH_AMERICA": "cole-oxbow",
    "MIDDLE_EAST": "lear-cedars",
    "ASIA": "hokusai-shower",
    "OCEANIA": "courbet-calm-sea",
    "WORLD": "church-twilight",
}
GROUPS = (
    ("LATAM", geo_es.LATAM),
    ("EUROPE", geo_es.EUROPE),
    ("NORTH_AMERICA", geo_es.NA),
    ("MIDDLE_EAST", set("AE SA QA KW BH OM JO LB IL IQ YE PS SY".split())),
    ("OCEANIA", {"AU", "NZ"}),
    ("ASIA", geo_es.APAC),
)
# Regions as stored by the engine on a job (used on the detail page when no country was chosen).
REGION_GROUP = {"LATAM": "LATAM", "EU": "EUROPE", "EMEA": "EUROPE", "NA": "NORTH_AMERICA",
                "AMER": "NORTH_AMERICA", "MENA": "MIDDLE_EAST", "APAC": "ASIA", "AFRICA": "WORLD"}

# ---------------------------------------------------------------- the paintings
# tone: "light" = light area behind the text (dark ink on it), "dark" = dark area (white ink).
MET, AIC, CMA = "The Metropolitan Museum of Art", "Art Institute of Chicago", "Cleveland Museum of Art"
PAINTINGS = {
    "kensett-lake-george": dict(
        artist="John Frederick Kensett", title="Lake George", date="1869", museum=MET,
        url="https://www.metmuseum.org/art/collection/search/11311", tone="light",
        alt="Pintura de un lago en calma entre montañas verdes bajo un cielo de nubes claras, con una roca y "
            "hierbas en la orilla."),
    "church-heart-andes": dict(
        artist="Frederic Edwin Church", title="Heart of the Andes", date="1859", museum=MET,
        url="https://www.metmuseum.org/art/collection/search/10481", tone="light",
        alt="Pintura de un valle andino con una cascada entre árboles tropicales y un volcán nevado al fondo."),
    "church-cotopaxi": dict(
        artist="Frederic Edwin Church", title="View of Cotopaxi", date="1857", museum=AIC,
        url="https://www.artic.edu/artworks/76571", tone="light",
        alt="Pintura del volcán Cotopaxi nevado sobre una selva con palmeras, una cascada y un río en calma."),
    "church-twilight": dict(
        artist="Frederic Edwin Church", title="Twilight in the Wilderness", date="1860", museum=CMA,
        url="https://www.clevelandart.org/art/1965.233", tone="dark",
        alt="Pintura de un atardecer de nubes rojas sobre un lago y colinas oscuras con bosque."),
    "homer-nassau": dict(
        artist="Winslow Homer", title="Shore and Surf, Nassau", date="1899", museum=MET,
        url="https://www.metmuseum.org/art/collection/search/11138", tone="light",
        alt="Acuarela de olas turquesa rompiendo contra rocas oscuras bajo un cielo gris, con un barco en el "
            "horizonte."),
    "greco-toledo": dict(
        artist="El Greco", title="View of Toledo", date="c. 1599-1600", museum=MET,
        url="https://www.metmuseum.org/art/collection/search/436575", tone="dark",
        alt="Pintura de la ciudad de Toledo sobre colinas verdes bajo un cielo de tormenta azul oscuro."),
    "gifford-tivoli": dict(
        artist="Sanford Robinson Gifford", title="Tivoli", date="1870", museum=MET,
        url="https://www.metmuseum.org/art/collection/search/10947", tone="light",
        alt="Pintura de un valle dorado con un río y un pueblo sobre una colina, bajo un sol velado."),
    "cole-oxbow": dict(
        artist="Thomas Cole", title="The Oxbow", date="1836", museum=MET,
        full_title="View from Mount Holyoke, Northampton, Massachusetts, after a Thunderstorm (The Oxbow)",
        url="https://www.metmuseum.org/art/collection/search/10497", tone="light",
        alt="Pintura de un río que forma una curva entre campos, con una tormenta que se aleja y un árbol "
            "roto en primer plano."),
    "heade-marshes": dict(
        artist="Martin Johnson Heade", title="High Tide on the Marshes", date="1872", museum=CMA,
        url="https://www.clevelandart.org/art/1915.697", tone="light",
        alt="Pintura de una marisma con montones de heno bajo un cielo gris de niebla."),
    "hokusai-shower": dict(
        artist="Katsushika Hokusai", title="Shower Below the Summit", date="c. 1830/33", museum=AIC,
        full_title="Shower Below the Summit (Sanka hakuu), from the series Thirty-Six Views "
                                       "of Mount Fuji",
        url="https://www.artic.edu/artworks/87008", tone="light",
        alt="Grabado japonés del monte Fuji rojo con nieve en la cumbre, nubes blancas y un rayo en la base."),
    "qu-ding-summer": dict(
        artist="Qu Ding", title="Summer Mountains", date="c. 1050", museum=MET,
        url="https://www.metmuseum.org/art/collection/search/39915", tone="dark",
        alt="Pintura china en seda de montañas escarpadas con bosques y un lago, en tinta y tonos ocre."),
    "lear-cedars": dict(
        artist="Edward Lear", title="The Cedars of Lebanon", date="1858", museum=AIC,
        url="https://www.artic.edu/artworks/242024", tone="light",
        alt="Acuarela de grandes cedros con ramas extendidas sobre un suelo claro y un cielo azul pálido."),
    "courbet-calm-sea": dict(
        artist="Gustave Courbet", title="The Calm Sea", date="1869", museum=MET,
        url="https://www.metmuseum.org/art/collection/search/436005", tone="light",
        alt="Pintura de una playa con dos barcas varadas, un mar verde en calma y un cielo lleno de nubes."),
}
# Where each painting is used, in words (for the credits page). Built from ART.
USED_FOR = {
    "kensett-lake-george": "Portada",
    "church-heart-andes": "Perú",
    "church-cotopaxi": "Latinoamérica y México",
    "homer-nassau": "El Caribe",
    "greco-toledo": "España",
    "gifford-tivoli": "Europa",
    "cole-oxbow": "Estados Unidos y Canadá",
    "lear-cedars": "Medio Oriente",
    "hokusai-shower": "Asia",
    "qu-ding-summer": "China, Hong Kong y Taiwán",
    "courbet-calm-sea": "Australia y Nueva Zelanda",
    "church-twilight": "Todo el mundo, África y el resto; Ofertas para ti",
    "heade-marshes": "Cómo funciona",
}
LICENCE = "Dominio público (CC0), imagen de acceso abierto del museo"


def _load_manifest():
    try:
        with open(os.path.join(HERE, "static", "atlas", "manifest.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


MANIFEST = _load_manifest()


def _asset(prefix):
    """Hashed file name in static/atlas that starts with prefix (fonts are copied there with a hash)."""
    try:
        names = sorted(n for n in os.listdir(os.path.join(HERE, "static", "atlas")) if n.startswith(prefix + "."))
    except OSError:
        return ""
    return names[0] if names else ""


FONT_DISPLAY = _asset("caslon-display-latin")
FONT_SANS = _asset("instrument-sans-latin")


def art_for_country(code):
    code = (code or "").upper()
    if not code:
        return ART["HOME"]
    if code in ART:
        return ART[code]
    for group, members in GROUPS:
        if code in members:
            return ART[group]
    return ART["WORLD"]


def art_for_job(j, pais=""):
    """The painting for a job page: the visitor's country when given, else the job's first place."""
    if pais:
        return art_for_country(pais)
    countries = j.get("eligibility_countries") or []
    if countries:
        return art_for_country(countries[0])
    for r in j.get("eligibility_regions") or []:
        if r in REGION_GROUP:
            return ART[REGION_GROUP[r]]
    return ART["WORLD"]


def caption(key):
    p = PAINTINGS[key]
    return f'{p["artist"]}, {p["title"]}, {p["date"]}. {p["museum"]}.'


def _srcset(files, fmt):
    return ", ".join(f"{STATIC_URL}{name} {w}w" for w, name in
                     sorted(((int(w), n) for w, n in files[fmt].items())))


def picture(key, e, sizes_wide, sizes_tall="100vw", eager=False, tall=True, cls="art", pic_cls=""):
    """<picture> with AVIF and WebP sources (tall crop on phones, wide elsewhere) and a JPEG <img>.
    e is the HTML escaper. Every value here comes from our own manifest, but it is escaped anyway."""
    m = MANIFEST.get(key)
    p = PAINTINGS[key]
    if not m:
        return ""
    wide = m["wide"]
    srcs = []
    if tall:
        t = m["tall"]
        for fmt, mime in (("avif", "image/avif"), ("webp", "image/webp"), ("jpg", "image/jpeg")):
            if fmt not in t["files"]:
                continue
            srcs.append(f'<source media="(max-width: 700px)" type="{mime}" srcset="{e(_srcset(t["files"], fmt))}" '
                        f'sizes="{e(sizes_tall)}" width="{t["w"][-1]}" height="{t["h"][-1]}">')
    for fmt, mime in (("avif", "image/avif"), ("webp", "image/webp")):
        srcs.append(f'<source type="{mime}" srcset="{e(_srcset(wide["files"], fmt))}" sizes="{e(sizes_wide)}">')
    fallback = wide["files"]["jpg"]
    mid = sorted(int(w) for w in fallback)[min(1, len(fallback) - 1)]
    load = 'fetchpriority="high" decoding="async"' if eager else 'loading="lazy" decoding="async"'
    img = (f'<img class="{e(cls)}" src="{STATIC_URL}{e(fallback[str(mid)])}" srcset="{e(_srcset(wide["files"], "jpg"))}" '
           f'sizes="{e(sizes_wide)}" width="{wide["w"][-1]}" height="{wide["h"][-1]}" alt="{e(p["alt"])}" {load}>')
    pc = f' class="{e(pic_cls)}"' if pic_cls else ""
    return f'<picture{pc}>{"".join(srcs)}{img}</picture>'


def blur_picture(key, e, tall=True):
    """The pre-blurred copy used by the scroll dissolve. Hidden (display: none) unless the browser supports
    scroll-driven animations, and lazy, so other browsers never download it. Decorative: empty alt."""
    m = MANIFEST.get(key, {}).get("blur")
    if not m:
        return ""
    w, t = m["wide"], m["tall"]
    srcs = []
    if tall:
        for fmt, mime in (("avif", "image/avif"), ("webp", "image/webp")):
            srcs.append(f'<source media="(max-width: 700px)" type="{mime}" srcset="{STATIC_URL}{e(t["files"][fmt])}">')
    srcs.append(f'<source type="image/avif" srcset="{STATIC_URL}{e(w["files"]["avif"])}">')
    img = (f'<img class="art" src="{STATIC_URL}{e(w["files"]["webp"])}" width="{w["w"]}" height="{w["h"]}" alt="" '
           f'loading="lazy" decoding="async" fetchpriority="low">')
    return f'<picture class="blurred" aria-hidden="true">{"".join(srcs)}{img}</picture>'


def hero_preload(key, e, sizes_wide, sizes_tall):
    """<link rel=preload> for the hero, split by media so a phone fetches only the tall crop."""
    m = MANIFEST.get(key)
    if not m:
        return ""
    w, t = m["wide"]["files"]["avif"], m["tall"]["files"]["avif"]
    return (f'<link rel="preload" as="image" type="image/avif" fetchpriority="high" media="(max-width: 700px)" '
            f'imagesrcset="{e(_srcset(m["tall"]["files"], "avif"))}" imagesizes="{e(sizes_tall)}">'
            f'<link rel="preload" as="image" type="image/avif" fetchpriority="high" media="(min-width: 701px)" '
            f'imagesrcset="{e(_srcset(m["wide"]["files"], "avif"))}" imagesizes="{e(sizes_wide)}">'
            if w and t else "")


def all_paintings():
    """Credits order: the home painting first, then as listed."""
    return list(PAINTINGS)
