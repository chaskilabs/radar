"""HTML rendering (the Atlas design: one public-domain landscape painting per country or region).
Every value that comes from the DB or the request goes through e().

Job text is untrusted (it can carry HTML or prompt injection): it is only ever escaped and shown,
never interpreted. No inline scripts or styles anywhere, so the CSP can stay strict.
"""
import html
import time
import json
import threading
from datetime import datetime, timezone
from urllib.parse import urlencode

import areas as AREAS
import atlas as A
import geo_es
import portals as P
import queries as Q

CONTACT = "hello@chaskilabs.com"
SITE = "https://jobs.chaskilabs.com"  # canonical origin for canonical, Open Graph and sitemap URLs (server sets it)
LIVE_HOURS = 12  # "Revisado" (vs "Última revisión") while the crawl really ran recently


def e(v):
    return html.escape("" if v is None else str(v), quote=True)


# ---------------------------------------------------------------- colour mode (light / dark / auto)
# The server reads the "modo" cookie and the request target once per request and puts them here
# (one thread per request, so a thread-local is safe). Templates read it; nothing is passed around.
MODES = {"claro": "light", "oscuro": "dark"}  # cookie value -> data-theme; anything else = auto
CTX = threading.local()


def _file_version(name):
    """Short content hash for cache-busting a non-hashed static file (?v=...), so a deploy never pairs new
    HTML with a stylesheet a browser or Cloudflare cached for a day."""
    import hashlib
    import os
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", name), "rb") as fh:
            return hashlib.sha1(fh.read()).hexdigest()[:10]
    except OSError:
        return "0"


CSS_VER = _file_version("t-atlas.css")


def _static_name(prefix):
    import glob
    import os
    names = sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", prefix + ".*.js")))
    return os.path.basename(names[0]) if names else ""


# The one small site-wide script: switches light/dark without a reload (the toggle links still go to /modo
# when script is off). Content-hashed name, served immutable.
MODO_JS = _static_name("modo")
# Filters update in place on the search page (fetch + swap of server-rendered fragments, no reload). Every
# link and form keeps working without it. Readable source: tools/app.src.js.
APP_JS = _static_name("app")
# /para-ti: the JS port of engine/skillmatch.py, the page script, the compiled taxonomy, the CV file reader and
# pdf.js (both lazy, only when a file is dropped). All content-hashed names (tools/build_match.py,
# tools/vendor_pdfjs.py).
SKILLMATCH_JS = _static_name("skillmatch")
PARATI_JS = _static_name("parati")


def _static_file(pattern):
    import glob
    import os
    names = sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", pattern)))
    return "/static/" + os.path.relpath(names[0], os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                              "static")).replace("\\", "/") if names else ""


MATCH_JSON = _static_file("match.*.json")
CVREAD_JS = _static_file("cvread.*.js")   # CV file -> text (tools/cvread.src.js), loaded when a file is dropped
PDF_JS = _static_file("pdfjs/pdf.min.*.mjs")
PDF_WORKER = _static_file("pdfjs/pdf.worker.min.*.mjs")
# OCR for scanned PDFs and photos of a CV: tesseract.js, self-hosted (static/ocr/README.md has the list, versions and
# sources). Fixed names: the tesseract worker builds the core and language file names itself. Only when every file
# is there does the page offer OCR (and the /para-ti CSP gain 'wasm-unsafe-eval', see server.py).
OCR_FILES = ("tesseract.min.js", "worker.min.js", "tesseract-core-simd-lstm.wasm.js", "tesseract-core-lstm.wasm.js",
             "spa.traineddata.gz", "eng.traineddata.gz", "por.traineddata.gz")


def _ocr_dir():
    import os
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "ocr")
    return "/static/ocr/" if all(os.path.isfile(os.path.join(d, f)) for f in OCR_FILES) else ""


OCR_DIR = _ocr_dir()
OCR_CREDIT = ('\n<p>Los CV escaneados y las fotos se leen en tu navegador con tesseract.js (licencia '
              '<a href="/static/ocr/LICENSE-tesseract.js.md">Apache 2.0</a>) y Tesseract OCR compilado para la web '
              '(tesseract.js-core, licencia <a href="/static/ocr/LICENSE-tesseract-core.txt">Apache 2.0</a>), con '
              'los modelos de español, inglés y portugués de tessdata (Apache 2.0), servidos desde este mismo '
              'sitio.</p>')
CV_ACCEPT = (".pdf,.docx,.docm,.doc,.odt,.rtf,.txt,.md,.markdown,.html,.htm,.pages,application/pdf,application/msword,"
             "application/vnd.openxmlformats-officedocument.wordprocessingml.document,"
             "application/vnd.oasis.opendocument.text,application/rtf,text/rtf,text/plain,text/markdown,text/html")
CV_ACCEPT_IMG = ",.jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
ESCO_NOTE = "Este servicio usa la clasificación ESCO de la Comisión Europea."


def set_context(mode="", target="/", proto=False):
    CTX.mode = mode if mode in MODES else ""
    CTX.target = target or "/"
    CTX.proto = bool(proto)  # ?proto=1: the two WebGL prototypes (opt-in, paused)
    CTX.globe = None         # globe summary for the country page, set by the server when proto is on


def proto_on():
    return getattr(CTX, "proto", False)


def current_mode():
    return getattr(CTX, "mode", "")


def mode_attr():
    m = current_mode()
    return f' data-theme="{MODES[m]}"' if m else ""


def parse_iso(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def ago(s, now=None):
    dt = parse_iso(s)
    if not dt:
        return "sin fecha"
    now = now or datetime.now(timezone.utc)
    sec = max(0, int((now - dt).total_seconds()))
    if sec < 3600:
        return f"hace {max(1, sec // 60)} min"
    if sec < 86400:
        return f"hace {sec // 3600} h"
    days = sec // 86400
    if days < 60:
        return f"hace {days} d"
    return dt.strftime("%d/%m/%Y")


def date_full(s):
    dt = parse_iso(s)
    return dt.strftime("%d/%m/%Y %H:%M UTC") if dt else "sin dato"


def num(v):
    return f"{int(v):,}".replace(",", ".")


def salary(j):
    if j.get("salary_min") is None or not j.get("salary_period"):
        return ""
    lo, hi = j["salary_min"], j.get("salary_max")
    per = Q.PERIODS.get(j["salary_period"], j["salary_period"])
    rng = num(lo) if not hi or hi == lo else f"{num(lo)} a {num(hi)}"
    return f"{j.get('salary_currency') or ''} {rng} / {per}".strip()



def eligibility_title(j):
    names = [geo_es.COUNTRIES.get(c, c) for c in j.get("eligibility_countries") or []]
    return ", ".join(names)



def _select(name, options, current, empty_label):
    out = [f'<select name="{name}" id="f-{name}"><option value="">{e(empty_label)}</option>']
    for val, label in options:
        sel = " selected" if val == current else ""
        out.append(f'<option value="{e(val)}"{sel}>{e(label)}</option>')
    out.append("</select>")
    return "".join(out)



def area_select(current, sid="f-area", name="area", empty_label="Todas"):
    """The area filter: one option per area ("all of it") and its specialties, grouped. Labels from areas.json."""
    out = [f'<select name="{e(name)}" id="{e(sid)}"><option value="">{e(empty_label)}</option>']
    for aid, alabel, specs in AREAS.options():
        out.append(f'<optgroup label="{e(alabel)}">')
        sel = " selected" if aid == current else ""
        out.append(f'<option value="{e(aid)}"{sel}>{e(alabel)}: todas</option>')
        for sid_, slabel in specs:
            sel = " selected" if sid_ == current else ""
            out.append(f'<option value="{e(sid_)}"{sel}>{e(slabel)}</option>')
        out.append("</optgroup>")
    out.append("</select>")
    return "".join(out)


LEVEL_FILTER_LABEL = "Nivel del puesto"


def level_options():
    return [(lv, AREAS.LEVEL_LABEL[lv]) for lv in AREAS.LEVEL_IDS]


def _table(head, rows, cls=""):
    th = "".join(f"<th>{e(h)}</th>" for h in head)
    tr = "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tbl"><table class="{cls}"><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'



def href(path, params=None):
    p = dict(params or {})
    return path + ("?" + urlencode(p) if p else "")


def place_names(j, limit=3):
    """Who can apply, in words: country names first, then regions. Long lists end in 'y N más'."""
    if j.get("eligibility_scope") == "global":
        return "Todo el mundo"
    names = [geo_es.COUNTRIES.get(c, c) for c in j.get("eligibility_countries") or []]
    names += [geo_es.REGION_NAMES.get(r, r) for r in j.get("eligibility_regions") or []]
    if not names:
        return "La oferta no lo dice"
    if len(names) <= limit:
        return ", ".join(names)
    return ", ".join(names[:limit]) + f" y {len(names) - limit} más"


def match_note(j, pais):
    """Why a job shows up for this country, when the label alone does not say it."""
    if not pais or pais in (j.get("eligibility_countries") or []):
        return ""
    name = geo_es.COUNTRIES.get(pais, pais)
    return f"incluye {name}"



ARROW = ('<svg class="go" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">'
         '<path d="M5 11 11 5M6 5h5v5" fill="none" stroke="currentColor" stroke-width="1.5" '
         'stroke-linecap="round" stroke-linejoin="round"/></svg>')


def monogram(name):
    """First letter or digit of the company name, uppercased. No invented logos."""
    for ch in name or "":
        if ch.isalnum():
            return ch.upper()
    return ""


# ---------------------------------------------------------------- trust and freshness (engine job_quality)
LANGS = (("es", "Español"), ("en", "Inglés"), ("pt", "Portugués"), ("de", "Alemán"), ("fr", "Francés"),
         ("it", "Italiano"), ("nl", "Neerlandés"))
GHOST_ORDER = ("evergreen_pool", "reposted", "posted_90d", "open_60d")


def _reasons(j):
    try:
        v = json.loads(j.get("ghost_reasons") or "[]")
    except (TypeError, ValueError):
        return []
    return [r for r in v if isinstance(r, dict) and isinstance(r.get("code"), str)] if isinstance(v, list) else []


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def ghost_reason_text(r):
    code = r.get("code")
    if code == "reposted":
        return f"republicada {_int(r.get('times'))} veces"
    if code == "open_60d":
        return f"abierta hace {_int(r.get('days'))} días"
    if code == "posted_90d":
        return f"publicada hace {_int(r.get('days'))} días"
    if code == "evergreen_pool":
        return "bolsa de talento"
    return ""


def ghost_note(j):
    """('Posible oferta fantasma', reason) when ghost=1; ('Abierta hace más de 60 días', '') when the only
    reason is open_60d with ghost=0; else ('', ''). A label for the visitor, never a verdict."""
    reasons = _reasons(j)
    if j.get("ghost"):
        for code in GHOST_ORDER:
            for r in reasons:
                if r["code"] == code:
                    return "Posible oferta fantasma", ghost_reason_text(r)
        return "Posible oferta fantasma", ""
    if reasons and all(r["code"] == "open_60d" for r in reasons):
        return "Abierta hace más de 60 días", ""
    return "", ""


def verified(j, now=None):
    """The speed promise made visible: when the company page last showed this job."""
    return f"verificada {ago(j.get('last_seen'), now)}" if j.get("last_seen") else ""


def status_line(j, now=None):
    """Mono caption under a result: verified time, then the ghost label or the soft hint."""
    parts = []
    v = verified(j, now)
    if v:
        parts.append(f"<span>{e(v)}</span>")
    label, why = ghost_note(j)
    if label:
        cls = "ghost" if j.get("ghost") else "hint"
        parts.append(f'<span class="{cls}">{e(label)}{": " + e(why) if why else ""}</span>')
    return f'<p class="job-status">{"".join(parts)}</p>' if parts else ""


# ---------------------------------------------------------------- public entry points (server.py)

def search_page(f, total, jobs, stats, now=None, **_):
    return atlas_search_page(f, total, jobs, stats, now)


def detail_page(j, stats, now=None, pais="", **_):
    return atlas_detail_page(j, now, pais)


def sources_page(stats=None, **_):
    return atlas_sources_page()


def credits_page(**_):
    return atlas_credits_page()


def error_page(code, msg, stats=None, **_):
    return atlas_error_page(code, msg)


def _panel_runs(rows):
    out = []
    for r in rows:
        closed = sum(_int(r.get(k)) for k in ("closed_missing", "closed_verified", "closed_gone", "closed_stale",
                                              "closed_excluded"))
        dur = r.get("duration_s")
        out.append((date_full(r.get("started_at")), r.get("mode") or "", f"{float(dur):.0f} s" if dur else "",
                    f"{_int(r.get('boards_crawled'))} / {_int(r.get('boards_failed'))}", _int(r.get("jobs_new")),
                    closed, f"{_int(r.get('closed_missing'))} / {_int(r.get('closed_verified'))} / "
                    f"{_int(r.get('closed_gone'))} / {_int(r.get('closed_stale'))} / {_int(r.get('closed_excluded'))}"))
    return out


def _panel_usage(u):
    """Anonymous usage (usage.py): per day, then the last 7 days' searches, origins and pages."""
    if not u:
        return ""
    days = [(d["day"], num(d["visitantes"]), num(d["vistas"]), num(d["busquedas"]), num(d["parati"]),
             num(d["clic_oferta"]), num(d["clic_portal"]), num(d.get("postular", 0))) for d in u["days"]]
    table = (_table(("Día (UTC)", "Visitantes", "Páginas vistas", "Búsquedas", "Para ti", "Clics a ofertas",
                     "Clics a portales", "Ayúdame a postular"), days) if days else '<p class="muted">Todavía no hay visitas contadas.</p>')
    return f"""<section><h2>Uso (anónimo)</h2>{table}
<div class="panel-grid">
  <section><h2>Búsquedas, 7 días</h2>{_table(("Búsqueda", "Veces"), u["busquedas"])}</section>
  <section><h2>De dónde llegan, 7 días</h2>{_table(("Origen", "Visitas"), u["origenes"])}</section>
  <section><h2>Páginas, 7 días</h2>{_table(("Página", "Vistas"), u["paginas"])}</section>
</div></section>"""


def _panel_age(at, now=None):
    if not at:
        return ""
    mins = max(0, int(((now if now is not None else time.time()) - at) // 60))
    when = "hace menos de un minuto" if mins == 0 else f"hace {mins} min"
    return f'<p class="muted">Cifras del catálogo calculadas {when}; se recalculan cada 15 minutos al abrir el panel.</p>'


def panel_wait_page(usage):
    """The first panel visit after a restart: catalogue numbers are being computed in the background."""
    body = f"""<div class="panel">
<h1 class="panel-h">Ver todo</h1>
<p>Estamos calculando las cifras del catálogo (tarda unos minutos). Recarga la página en un rato.</p>
{_panel_usage(usage)}
</div>"""
    return atlas_page("Ver todo", body, "")


def panel_page(s, now=None):
    fresh_rows = [(src, ago(mx, now), date_full(mx), date_full(mn), n) for src, mx, mn, n in s["crawl_freshness"]]
    rev_jobs = "".join(
        f'<li><a href="/oferta?{e(urlencode({"id": i}))}">{e(t)}</a> <span class="muted">{e(c)}</span>'
        f'<br><code>{e(loc or "(vacío)")}</code></li>' for i, t, c, loc in s["needs_review_jobs"])
    runs = s.get("crawl_runs")
    runs_html = (_table(("Inicio", "Modo", "Duración", "Boards ok / fallidos", "Nuevas", "Cerradas",
                         "Cerradas por regla (faltan / 404 / board caído / sin ver 14 d / excluido)"),
                        _panel_runs(runs), "runs")
                 if runs else '<p class="muted">Sin datos de crawl_runs (la tabla no existe todavía).</p>')
    qs = s.get("quality")
    if qs:
        qual = f"""<dl class="totals">
  <div><dt>Revisadas</dt><dd>{num(qs['checked'])}</dd></div>
  <div><dt>Ocultas (posible fraude)</dt><dd>{num(qs['hidden'])}</dd></div>
  <div><dt>Posible fantasma</dt><dd>{num(qs['ghost'])}</dd></div>
  <div><dt>Abiertas 60 a 90 días</dt><dd>{num(qs['hint'])}</dd></div>
</dl>
{_table(('Idioma', 'Ofertas'), qs['langs'])}"""
    else:
        qual = '<p class="muted">Sin datos de job_quality (la tabla no existe todavía).</p>'
    body = f"""<div class="panel">
<h1 class="panel-h">Ver todo</h1>
{_panel_age(s.get("computed_at"), now)}
<dl class="totals">
  <div><dt>Visibles</dt><dd>{num(s['open_jobs'])}</dd></div>
  <div><dt>Abiertas (incl. sin ver 72 h)</dt><dd>{num(s['open_all'])}</dd></div>
  <div><dt>En la base</dt><dd>{num(s['all_jobs'])}</dd></div>
  <div><dt>Empresas con ofertas</dt><dd>{num(s['companies'])}</dd></div>
  <div><dt>Por revisar</dt><dd>{num(s['needs_review_total'])}</dd></div>
</dl>
{_panel_usage(s.get("usage"))}
<section><h2>Últimas ejecuciones del crawl</h2>{runs_html}</section>
<section><h2>Calidad</h2>{qual}</section>
<div class="panel-grid">
  <section><h2>Por fuente</h2>{_table(('Fuente', 'Ofertas'), s['by_source'])}</section>
  <section><h2>Por modalidad</h2>{_table(('Modalidad', 'Ofertas'), s['by_workplace'])}</section>
  <section><h2>Por alcance</h2>{_table(('Alcance', 'Ofertas'), s['by_scope'])}</section>
  <section><h2>Distribución</h2>{_table(('Política', 'Ofertas'), s['by_distribution'])}</section>
  <section><h2>Países más nombrados</h2>{_table(('País', 'Ofertas'), s['top_countries'])}</section>
  <section><h2>Regiones</h2>{_table(('Región', 'Ofertas'), s['regions'])}</section>
  <section><h2>Con salario</h2>{_table(('Periodo', 'Ofertas'), s['salary'])}</section>
  <section><h2>Empresas probadas</h2>{_table(('Estado', 'Boards'), s['companies_table'])}</section>
</div>
<section><h2>Frescura del crawl</h2>{_table(('Fuente', 'Última vez', 'Más reciente', 'Más antigua', 'Empresas'), fresh_rows)}</section>
<section><h2>Ubicaciones por revisar</h2>{_table(('Texto de ubicación', 'Ofertas'), s['needs_review_locations'], 'loc')}</section>
<section><h2>Ofertas por revisar (últimas 50)</h2><ul class="review-list">{rev_jobs}</ul></section>
</div>"""
    return atlas_page("Ver todo", body, "")


# ---------------------------------------------------------------- Atlas
# Each country or region gets a public-domain landscape painting (atlas.py has the map and the files).
# Home: the painting runs full-bleed with the sentence picker and search on its calm area, and a museum
# caption under it. Results read as a numbered catalogue with hairline rules. Detail:
# a narrow band of the job's painting, then the company's own words as wall text. No script, no inline style.

# Prototypes (?proto=1): one module script, deferred by nature, which loads the rest lazily. No inline code.
PROTO_HEAD = ('<link rel="stylesheet" href="/static/proto/proto.css">\n'
              '<script type="module" src="/static/proto/proto.js"></script>')

ATLAS_SIZES_WIDE = "100vw"   # full-bleed: the painting spans the viewport
ATLAS_SIZES_TALL = "100vw"
ATLAS_SIZES_THUMB = "(max-width: 700px) calc(100vw - 32px), 320px"


def atlas_href(path, params=None):
    if proto_on():
        params = {**(params or {}), "proto": "1"}
    return href(path, params)


NAV = [("/", "Buscar", "n-buscar"), ("/para-ti", "Para ti", "n-parati"), ("/empresas", "Empresas", "n-empresas"),
       ("/fuentes", "Preguntas", "n-fuentes"), ("/creditos", "Créditos", "n-creditos")]


def atlas_page(title, body, active, preload="", head="", foot_extra=""):
    cur = ' aria-current="page"'
    links = "".join(f'<a href="{e(atlas_href(u))}"{cur if u == active else ""}>{t}</a>' for u, t, _ in NAV)
    art_css = A.MANIFEST.get("_css")
    art_link = f'<link rel="stylesheet" href="/static/atlas/{e(art_css)}">' if art_css else ""
    return f"""<!doctype html>
<html lang="es"{mode_attr()}>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="color-scheme" content="{ {"claro": "light", "oscuro": "dark"}.get(current_mode(), "light dark") }">
<title>{e(title)}</title>
{head}
<link rel="preload" href="/static/atlas/{A.FONT_DISPLAY}" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="/static/atlas/{A.FONT_SANS}" as="font" type="font/woff2" crossorigin>
{preload}
<link rel="stylesheet" href="/static/t-atlas.css?v={CSS_VER}">
{art_link}
{f'<script defer src="/static/{MODO_JS}"></script>' if MODO_JS else ""}
{f'<script defer src="/static/{APP_JS}"></script>' if APP_JS and active in ("/", "/empresas") and not proto_on() else ""}
{PROTO_HEAD if proto_on() else ""}
{f'<script defer src="/static/{SKILLMATCH_JS}"></script><script defer src="/static/{PARATI_JS}"></script>' if active == "/para-ti" and SKILLMATCH_JS and PARATI_JS else ""}
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
</head>
<body class="t-atlas">
<a class="skip" href="#contenido">Saltar al contenido</a>
<header class="bar">
  <a class="brand" href="{e(atlas_href("/"))}">radar <span>empleos</span></a>
  <div class="bar-end">
    <nav class="nav" aria-label="Secciones">{links}</nav>
    {atlas_toggle()}
  </div>
</header>
<main id="contenido">
{body}
</main>
<footer class="foot">
  <p>Ofertas tomadas de la página de empleo de cada empresa.
  <a href="{e(atlas_href("/fuentes"))}">Preguntas frecuentes</a> · <a href="mailto:{CONTACT}">{CONTACT}</a></p>
  {foot_extra}
  {atlas_auto_link()}
</footer>
</body>
</html>"""


SUN = ('<svg class="tg-ico tg-sun" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">'
       '<circle cx="8" cy="8" r="3" fill="none" stroke="currentColor" stroke-width="1.4"/>'
       '<path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M3.4 12.6l1.1-1.1'
       'M11.5 4.5l1.1-1.1" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>')
MOON = ('<svg class="tg-ico tg-moon" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">'
        '<path d="M13.2 10.1A5.6 5.6 0 0 1 5.9 2.8a5.6 5.6 0 1 0 7.3 7.3Z" fill="none" stroke="currentColor" '
        'stroke-width="1.4" stroke-linejoin="round"/></svg>')


def mode_link(m):
    back = getattr(CTX, "target", "/") or "/"
    return "/modo?" + urlencode({"m": m, "volver": back})


def atlas_toggle():
    """A pill switch (sun, moon, knob). Without script there are two links in the same spot and the CSS
    shows the one that leads to the opposite of the EFFECTIVE mode: the cookie when set, else the OS."""
    track = f'<span class="tg-track" aria-hidden="true">{SUN}{MOON}<span class="tg-knob"></span></span>'
    return (f'<span class="toggle">'
            f'<a class="tg tg-to-dark" href="{e(mode_link("oscuro"))}" aria-label="Cambiar a modo oscuro">{track}</a>'
            f'<a class="tg tg-to-light" href="{e(mode_link("claro"))}" aria-label="Cambiar a modo claro">{track}</a>'
            f'</span>')


def atlas_auto_link():
    """A quiet way back to following the system; hidden unless a mode is forced (the script shows it
    when the visitor switches without a reload)."""
    hidden = "" if current_mode() else " hidden"
    return (f'<p class="auto-mode"{hidden}><a href="{e(mode_link("auto"))}">Usar el modo del sistema</a></p>')


def atlas_caption(key):
    """Museum label under a painting: artist, title in italic, date, museum; links to the credits."""
    p = A.PAINTINGS[key]
    return (f'<p class="cap"><span class="cap-k">{e(p["artist"])}, <cite>{e(p["title"])},</cite> {e(p["date"])}.'
            f' {e(p["museum"])}.</span> <a href="{e(atlas_href("/creditos"))}#{e(key)}">Dominio público</a></p>')


def atlas_filter_links(f, key, label, options, path="/"):
    """A quiet row of text links (one per value) that keeps every other filter. Current value is marked."""
    base = {k: v for k, v in f.items() if k not in ("pagina", key)}
    out = []
    for val, text in [("", options[0])] + list(options[1]):
        params = {**base, key: val} if val else base
        cur = ' aria-current="true"' if (f.get(key) or "") == val else ""
        out.append(f'<a class="opt" href="{e(atlas_href(path, params))}"{cur}>{e(text)}</a>')
    return (f'<div class="opt-group" role="group" aria-label="{e(label)}">'
            f'<span class="opt-k">{e(label)}</span>{"".join(out)}</div>')


def atlas_live(stats, now=None):
    if not stats or not stats.get("open_jobs"):
        return ""
    when = e(ago(stats.get("last_crawl"), now))
    dt = parse_iso(stats.get("last_crawl"))
    fresh = dt and ((now or datetime.now(timezone.utc)) - dt).total_seconds() < LIVE_HOURS * 3600
    lead = "Revisado" if fresh else "Última revisión"
    return f'<p class="live">{lead} {when}</p>'


def atlas_hero(f, stats, intro, key):
    countries = [(c, n) for c, n in geo_es.country_options()]
    sources = [(s, Q.SOURCE_LABEL.get(s, s)) for s in Q.SOURCES]
    periods = [("year", "al año"), ("month", "al mes"), ("hour", "por hora")]
    more_open = any(k in f for k in ("fuente", "salario", "idioma", "area"))
    per_opts = "".join(f'<option value="{v}"{" selected" if f.get("periodo", "year") == v else ""}>{l}</option>'
                       for v, l in periods)
    keep = "".join(f'<input type="hidden" name="{k}" value="{e(f[k])}">'
                   for k in ("modalidad", "fresco", "nivel", "empresa") if k in f)
    area_field = ""
    if AREAS.AREA_IDS:
        rel = " checked" if f.get("rel") == "1" else ""
        area_field = (f'<label class="field"><span>Área</span>{area_select(f.get("area"))}</label>'
                      f'<label class="chk"><input type="checkbox" name="rel" value="1"{rel}>'
                      f'<span>Incluir áreas relacionadas</span></label>')
    lede = ""
    if intro and stats and stats.get("companies"):
        lede = (f'<p class="lede">Ofertas tomadas directo de las páginas de empleo de {num(stats["companies"])} '
                f'empresas. Elige tu país y ves solo las que te aceptan, con la frase de la oferta que lo prueba. '
                f'<a href="{e(atlas_href("/empresas"))}">Ver qué empresas te aceptan</a>'
                f'<span class="lede-cv"><a href="{e(atlas_href("/para-ti"))}">¿Tienes tu CV? Encuentra las ofertas '
                f'que encajan contigo</a></span></p>')
    tone = A.PAINTINGS[key]["tone"]
    size = "hero-tall" if intro else "hero-short"
    gl = ""
    if proto_on():
        src = A.MANIFEST.get(key, {}).get("wide", {}).get("files", {}).get("webp", {}).get("1600")
        gl = f' data-gl-src="{A.STATIC_URL}{e(src)}"' if src else ""
    return f"""<section class="hero {size} tone-{tone}" aria-label="Buscar ofertas">
<div class="plate art-{e(key)}"{gl}>
  {A.blur_picture(key, e)}
  {A.picture(key, e, ATLAS_SIZES_WIDE, ATLAS_SIZES_TALL, eager=True, pic_cls="sharp")}
  <form class="finder" method="get" action="/" role="search">
    {keep}{'<input type="hidden" name="proto" value="1">' if proto_on() else ""}
    <div class="copy">
      <h1 class="picker"><label for="f-pais">Puedo postular desde</label>
        <span class="picker-box">{_select('pais', countries, f.get('pais'), 'elige un país')}</span></h1>
      {lede}
    </div>
    <div class="card">
      <div class="finder-row">
        <label class="sr-only" for="f-q">Puesto, empresa o palabra (opcional)</label>
        <input id="f-q" type="search" name="q" value="{e(f.get('q', ''))}" maxlength="120" placeholder="Puesto, empresa o palabra" autocomplete="off">
        <button type="submit">Ver ofertas</button>
      </div>
      <details class="more"{" open" if more_open else ""}>
        <summary>Más filtros</summary>
        <div class="more-grid">
          <label class="field"><span>Idioma de la oferta</span>{_select('idioma', LANGS, f.get('idioma'), 'Todos')}</label>
          <label class="field"><span>Fuente</span>{_select('fuente', sources, f.get('fuente'), 'Todas')}</label>
          <div class="field field-sal"><span>Salario mínimo</span>
            <div class="sal-row">
              <input type="text" inputmode="numeric" name="salario" value="{e(f.get('salario', ''))}" maxlength="9" placeholder="80000" aria-label="Monto mínimo">
              <select name="periodo" aria-label="Periodo">{per_opts}</select>
            </div>
          </div>
          {area_field}
        </div>
      </details>
    </div>
  </form>
</div>
{atlas_caption(key)}
</section>"""


RECRUITER_NOTE = "Publicada por una reclutadora"  # board marked companies.kind = 'recruiter'


def atlas_job_row(j, f, n, now=None):
    t = e(j.get("title") or "(sin título)")
    params = {"id": j["id"]}
    if f.get("pais"):
        params["pais"] = f["pais"]
    link = atlas_href("/oferta", params)
    co = j.get("company_name") or ""
    meta = [f"<span>{e(co)}</span>"] if co else []
    if j.get("recruiter"):
        meta.append(f"<span>{RECRUITER_NOTE}</span>")
    if (j.get("workplace") or "unknown") != "unknown":
        meta.append(f'<span>{e(Q.WORKPLACE_LABEL.get(j["workplace"], j["workplace"]))}</span>')
    sal = salary(j)
    if sal:
        meta.append(f"<span>{e(sal)}</span>")
    scope = j.get("eligibility_scope") or "unknown"
    if scope == "global":
        who = ["<span>Postulan desde cualquier país</span>"]
    elif scope == "unknown":
        who = ["<span>La oferta no dice desde dónde postular</span>"]
    else:
        who = [f'<span title="{e(eligibility_title(j))}">Postulan desde {e(place_names(j))}</span>']
        note = match_note(j, f.get("pais"))
        if note:
            who.append(f'<span class="inc">{e(note)}</span>')
    if j.get("needs_review") and scope != "unknown":
        who.append("<span>por revisar</span>")
    quote = (j.get("evidence_quotes") or [""])[0]
    quote_html = f'<p class="job-q">“{e(quote[:240])}”</p>' if quote else ""
    status = status_line(j, now)
    fresh = j.get("posted_at") or j.get("first_seen")
    meta.append(f'<span class="m-age">{e(ago(fresh, now))}</span>')
    return f"""<li class="job">
  <span class="no" aria-hidden="true">No. {n:03d}</span>
  <span class="tile" aria-hidden="true">{e(monogram(co))}</span>
  <div class="job-main">
    <h2 class="job-h"><a class="job-title" href="{e(link)}">{t}</a></h2>
    <p class="job-meta">{''.join(meta)}</p>
    <p class="job-who">{''.join(who)}</p>
    {quote_html}
    {status}
  </div>
  <p class="job-when"><time datetime="{e(fresh)}">{e(ago(fresh, now))}</time></p>
</li>"""


def atlas_search_parts(f, total, jobs, stats, now=None):
    """(painting key, hero html, results html): the two regions the in-place update swaps."""
    filtered = any(k in f for k in ("q", "pais", "modalidad", "fresco", "fuente", "salario", "empresa", "area", "nivel"))
    pg = f.get("pagina", 1)
    intro = not filtered and pg == 1
    key = A.art_for_country(f.get("pais"))
    first = (pg - 1) * Q.PER_PAGE
    if jobs:
        listing = '<ol class="jobs">' + "\n".join(atlas_job_row(j, f, first + i + 1, now)
                                                  for i, j in enumerate(jobs)) + "</ol>"
    else:
        listing = ('<div class="empty"><p>No hay ofertas abiertas con estos filtros.</p>'
                   '<p>Prueba quitar la palabra clave o ampliar la fecha de publicación.</p></div>')
    last = max(1, (total + Q.PER_PAGE - 1) // Q.PER_PAGE)
    base = {k: v for k, v in f.items() if k != "pagina"}
    prev = nxt = ""
    if pg > 1:
        prev = f'<a class="pg-link" rel="prev" href="{e(atlas_href("/", {**base, "pagina": pg - 1}))}">Anterior</a>'
    if pg < last and pg < Q.MAX_PAGE:
        nxt = f'<a class="pg-link" rel="next" href="{e(atlas_href("/", {**base, "pagina": pg + 1}))}">Siguiente</a>'
    nav = f'<span>{prev}</span><span class="pg">Página {pg} de {last}</span><span>{nxt}</span>'
    at = ""
    if "empresa" in f:
        name = (jobs[0].get("company_name") if jobs else "") or f["empresa"].split(":", 1)[1]
        at = f" en {e(name)}"
    if "pais" in f:
        head = (f'<strong>{num(total)}</strong> ofertas{at} aceptan postulantes desde '
                f'{e(geo_es.COUNTRIES.get(f["pais"], f["pais"]))}. Las más recientes primero.')
    else:
        head = f'<strong>{num(total)}</strong> ofertas abiertas{at}, las más recientes primero.'
    opts = (atlas_filter_links(f, "modalidad", "Modalidad",
                               ("Todas", [("remoto", "Remoto"), ("hibrido", "Híbrido"), ("presencial", "Presencial")]))
            + atlas_filter_links(f, "fresco", "Publicada",
                                 ("Cuando sea", [("24h", "24 horas"), ("3d", "3 días"), ("7d", "7 días")]))
            + atlas_filter_links(f, "nivel", LEVEL_FILTER_LABEL, ("Todos", level_options())))
    cat = f"""<section class="cat" aria-label="Ofertas">
  <div class="cat-head">
    <p class="result-head" tabindex="-1">{head}</p>
    {atlas_live(stats, now)}
  </div>
  <nav class="opts" aria-label="Filtros rápidos">{opts}</nav>
  {atlas_company_hint(f)}
  {listing}
  <nav class="pager" aria-label="Páginas">{nav}</nav>
  {atlas_portals(f)}
</section>"""
    return key, atlas_hero(f, stats, intro, key), cat


def atlas_portals(f):
    """Links that open the same keyword search on other portals (built here, never fetched: no counts)."""
    found = P.links(f.get("q"), f.get("pais"))
    if not found:
        return ""
    refs = P.referral_links(f.get("q"))
    def out(name):  # through /ir (counts the click, rebuilds the same URL server side)
        return href("/ir", {"portal": name, "q": f.get("q") or "", **({"pais": f["pais"]} if f.get("pais") else {})})
    items = "".join(f'<li><a href="{e(out(name))}" target="_blank" rel="nofollow noopener noreferrer">{e(name)}</a></li>'
                    for name, u in found)
    items += "".join(f'<li><a href="{e(out(name))}" target="_blank" rel="sponsored nofollow noopener noreferrer">{e(name)}</a>'
                     f' <span class="portals-ref">(enlace de referido)</span></li>' for name, u in refs)
    ref_note = (" Con el de referido, radar puede recibir una comisión "
                f'(<a href="{e(atlas_href("/fuentes"))}#referidos">más</a>).') if refs else ""
    return f"""<aside class="portals" aria-label="Otros portales">
    <p class="portals-h">Busca «{e(" ".join(f["q"].split())[:P.MAX_Q])}» también en otros portales</p>
    <ul class="portals-l">{items}</ul>
    <p class="portals-n">Se abren en otra pestaña.{ref_note}</p>
  </aside>"""


def atlas_company_hint(f):
    """Under the filters of a country search: the way to the company ranking (and back out of ?empresa)."""
    if "empresa" in f:
        rest = {k: v for k, v in f.items() if k not in ("empresa", "pagina")}
        return (f'<p class="co-hint"><a href="{e(atlas_href("/", rest))}">Ver ofertas de todas las empresas</a></p>')
    if "pais" in f:
        name = geo_es.COUNTRIES.get(f["pais"])
        if name:
            return (f'<p class="co-hint"><a href="{e(atlas_href("/empresas", {"pais": f["pais"]}))}">'
                    f'Qué empresas te aceptan desde {e(name)}</a></p>')
    return ""


SEARCH_TITLE = "radar empleos: ofertas directo de las empresas"


def atlas_search_page(f, total, jobs, stats, now=None):
    key, hero, cat = atlas_search_parts(f, total, jobs, stats, now)
    # the live region stays put across in-place updates (app.js writes the new count into it)
    body = f"""{hero}
<div class="sheet">
{atlas_globe(f)}
<p class="sr-only" id="anuncio" role="status" aria-live="polite"></p>
{cat}
</div>"""
    pre = A.hero_preload(key, e, ATLAS_SIZES_WIDE, ATLAS_SIZES_TALL)
    return atlas_page(SEARCH_TITLE, body, "/", preload=pre)


def search_partial(f, total, jobs, stats, now=None):
    """Only the hero and the results, for the in-place update (request header X-Radar-Partial: 1).
    The same escaped server markup as the full page, in a minimal valid document: opened directly it is a
    plain unstyled list (never indexed), and a top-level navigation never sends that header anyway."""
    _, hero, cat = atlas_search_parts(f, total, jobs, stats, now)
    return f"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="robots" content="noindex">
<title>{e(SEARCH_TITLE)}</title>
</head>
<body>
{hero}
{cat}
</body>
</html>"""


def atlas_globe(f):
    """Prototype 1: where the jobs open to this country are located. The list is the content (and the
    fallback without script or WebGL); the globe is drawn into the canvas by /static/proto/globe.js."""
    g = getattr(CTX, "globe", None)
    pais = f.get("pais")
    if not (proto_on() and pais and g):
        return ""
    import globo as G
    lat, lng = G.CENTROIDS.get(pais, (0.0, 0.0))
    rows = "".join(f'<li><span class="gl-name">{e(nm)}</span><span class="gl-n">{num(n)}</span></li>'
                   for _, nm, n in g["top"])
    where = e(geo_es.COUNTRIES.get(pais, pais))
    cap = f'{num(g["total"])} ofertas aceptan {where}<span class="sep">·</span>{num(g["countries"])} países'
    return f"""<section class="globe-sec" aria-labelledby="globe-h" data-pais="{e(pais)}" data-lat="{lat:.2f}" data-lng="{lng:.2f}">
  <div class="globe-box" aria-hidden="true"><canvas class="globe-canvas" width="880" height="880"></canvas></div>
  <div class="globe-text">
    <p class="globe-cap">{cap}</p>
    <h2 id="globe-h" class="globe-h">Dónde están las ofertas que te aceptan</h2>
    <p class="globe-note">Países donde trabaja el equipo de cada oferta, según su ubicación publicada.</p>
    <ol class="globe-list">{rows}</ol>
  </div>
</section>"""


def atlas_band(key, eager=True):
    """A narrow painting band with its caption (detail, sources and credits pages)."""
    tone = A.PAINTINGS[key]["tone"]
    return (f'<div class="band tone-{tone}"><div class="plate plate-band art-{e(key)}">'
            f'{A.blur_picture(key, e, tall=False)}'
            f'{A.picture(key, e, ATLAS_SIZES_WIDE, ATLAS_SIZES_TALL, eager=eager, tall=False, pic_cls="sharp")}</div>'
            f'{atlas_caption(key)}</div>')


def atlas_detail_page(j, now=None, pais=""):
    co = j.get("company_name") or ""
    key = A.art_for_job(j, pais)
    quotes = "".join(f"<blockquote><p>{e(q)}</p></blockquote>" for q in j.get("evidence_quotes") or [])
    quotes_block = (f'<figure class="wall"><figcaption>Lo dice la oferta</figcaption>{quotes}</figure>'
                    if quotes else '<p class="muted">La oferta no dice desde dónde se puede postular.</p>')
    review = ('<p class="note">La ubicación y el texto no coinciden del todo o son ambiguos. '
              'Confírmalo en la oferta original.</p>') if j.get("needs_review") else ""
    countries = ", ".join(e(geo_es.COUNTRIES.get(c, c)) for c in j.get("eligibility_countries") or [])
    regions = ", ".join(e(geo_es.REGION_NAMES.get(r, r)) for r in j.get("eligibility_regions") or [])
    full = ", ".join(x for x in (countries, regions) if x)
    places = place_names(j, limit=6)
    rows = [("Empresa", e(co)),
            ("Ubicación", e(j.get("location_raw") or "sin dato")),
            ("Modalidad", e(Q.WORKPLACE_LABEL.get(j.get("workplace") or "unknown", "Sin dato")))]
    if j.get("department"):
        rows.append(("Área", e(j["department"])))
    if j.get("employment_type"):
        rows.append(("Tipo", e(j["employment_type"])))
    sal = salary(j)
    rows.append(("Salario", e(sal) if sal else '<span class="muted">No publicado</span>'))
    rows.append(("Publicada", f'{e(date_full(j.get("posted_at")))} <span class="muted">({e(ago(j.get("posted_at"), now))})</span>'))
    rows.append(("Vista por primera vez", e(date_full(j.get("first_seen")))))
    rows.append(("Verificada", f'{e(date_full(j.get("last_seen")))} <span class="muted">({e(ago(j.get("last_seen"), now))})</span>'))
    rows.append(("Fuente", e(j.get("source_label") or j.get("source"))))
    lang = dict(LANGS).get(j.get("lang") or "")
    if lang:
        rows.append(("Idioma", e(lang)))
    dl = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in rows)
    label, why = ghost_note(j)
    ghost_html = ""
    if label:
        ghost_html = (f'<p class="detail-status"><span class="{"ghost" if j.get("ghost") else "hint"}">'
                      f'{e(label)}{": " + e(why) if why else ""}</span></p>')
    summary_html = ""
    if j.get("summary"):
        summary_html = (f'<section class="summary"><h2>Resumen</h2><p>{e(j["summary"])}</p>'
                        '<p class="muted small">Extracto de la oferta. El texto completo está en la página de la empresa.</p></section>')
    link = ""
    if j.get("url"):
        link = (f'<p class="cta-row"><a class="cta" href="{e(href("/ir", {"id": j["id"]}))}" rel="noopener nofollow noreferrer" '
                f'target="_blank">Ver oferta original{ARROW}</a> <span class="muted small">Se abre en el sitio de '
                f'{e(co or "la empresa")}</span></p>'
                f'<p class="apply-soon"><a href="{e(href("/postular", {"id": j["id"]}))}" rel="nofollow">'
                'Ayúdame a postular (pronto)</a></p>')
    closed = "" if j.get("is_open", 1) else '<p class="note">Esta oferta ya no aparece en el sitio de la empresa.</p>'
    fresh = j.get("posted_at") or j.get("first_seen")
    back = atlas_href("/", {"pais": pais} if pais else None)
    body = f"""{atlas_band(key)}
<article class="detail">
  <p class="back"><a href="{e(back)}">Volver a la búsqueda</a></p>
  <header class="detail-head">
    <p class="detail-co"><span class="tile" aria-hidden="true">{e(monogram(co))}</span><span>{e(co)}</span>{f'<span class="sep">·</span><span>{RECRUITER_NOTE}</span>' if j.get("recruiter") else ""}<span class="sep">·</span><time datetime="{e(fresh)}">{e(ago(fresh, now))}</time><span class="sep">·</span><span>{e(verified(j, now))}</span></p>
    <h1>{e(j.get('title'))}</h1>
  </header>
  {closed}
  {ghost_html}
  <section class="who" aria-labelledby="quien">
    <h2 id="quien">Quién puede postular</h2>
    <p class="who-big">{e(places)}</p>
    {f'<p class="muted small">Lista completa: {full}</p>' if " más" in places else ''}
    {quotes_block}
    {review}
  </section>
  {link}
  <dl class="facts">{dl}</dl>
  {summary_html}
</article>"""
    return atlas_page(f"{j.get('title') or 'Oferta'} en {co}", body, "")


def atlas_sources_page():
    cred = e(atlas_href("/creditos"))
    body = f"""{atlas_band("heade-marshes")}
<article class="prose faq">
<h1>Preguntas frecuentes</h1>
<h2 id="origen">¿De dónde salen las ofertas?</h2>
<p>De la página de empleo pública de cada empresa, publicada en su sistema de reclutamiento. No copiamos bolsas
de trabajo de terceros. Solo mostramos un extracto corto: para leer la oferta completa y postular, usa
<em>Ver oferta original</em>, que lleva al sitio de la empresa.</p>
<h2 id="quien">¿Cómo sé si puedo postular desde mi país?</h2>
<p>Leemos la ubicación y el texto de cada oferta y anotamos desde qué países o regiones se puede postular, con la
frase exacta de la oferta que lo justifica. Si es ambigua la marcamos como <em>por revisar</em>. Al filtrar por
país ves las ofertas abiertas a todo el mundo, las que nombran tu país y las que nombran una región que lo incluye
(por ejemplo Latinoamérica).</p>
<h2 id="frescura">¿Qué tan actualizadas están?</h2>
<p>Revisamos cada empresa varias veces al día. Mostramos cuándo la empresa publicó la oferta y cuándo la vimos por
primera vez. Si una oferta desaparece de la página de la empresa, sale de los resultados.</p>
<h2 id="encaje">¿Cómo funciona Ofertas para ti?</h2>
<p>Lees tu CV en tu navegador, confirmas tus habilidades, cargos, áreas, nivel e idiomas, y comparamos eso con cada
oferta. Las habilidades poco comunes pesan más que las muy comunes. Mostramos hasta 100 ofertas, de mayor a menor
encaje, con el porqué de cada una. Es una guía: lee siempre la oferta.</p>
<p>Está en beta: la seguimos midiendo y afinando.</p>
<h2 id="formatos">¿Qué formatos de CV acepta?</h2>
<p>PDF, Word (DOCX o DOC), ODT, RTF, TXT y Pages, hasta 10 MB. También una foto o un escaneo del CV (JPG, PNG
o WEBP): el texto se reconoce en tu navegador. Si algo falla, puedes pegar el texto del CV.</p>
<h2 id="privacidad">¿Qué pasa con mi CV?</h2>
<p>Tu CV no sale de tu computadora: se lee en tu navegador. Al servidor solo llega una lista anónima de
habilidades para buscar ofertas, y no la guardamos.</p>
<p>Para saber qué mejorar contamos visitas, búsquedas y clics de forma anónima: sin cookies, sin guardar tu IP y
sin nada de tu perfil.</p>
<p>Si marcas <em>Recordar mi perfil</em>, el perfil (sin el CV) queda guardado en este navegador por 30 días.
En una computadora compartida, desmárcalo o usa <em>Borrar mi perfil</em>.</p>
<h2 id="habilidades">¿De dónde sale la lista de habilidades?</h2>
<p>{e(ESCO_NOTE)} Usamos una selección de sus etiquetas, combinada con términos escritos a mano. Detalles y
licencia en <a href="{cred}#habilidades">Créditos</a>.</p>
<h2 id="pinturas">¿Y las pinturas?</h2>
<p>Cada país o región tiene una pintura de paisaje de dominio público, cortesía de su museo. La lista completa
está en <a href="{cred}">Créditos</a>.</p>
<h2 id="referidos">¿Ganan algo con los enlaces a otros portales?</h2>
<p>Con la mayoría no. Los enlaces marcados como <em>enlace de referido</em> pueden darnos una comisión si
postulas por ahí; no cambian el orden de los resultados.</p>
<h2 id="errores">Encontré un error o soy una empresa</h2>
<p>Escríbenos a <a href="mailto:{CONTACT}">{CONTACT}</a>. Si eres una empresa y quieres que retiremos tus
ofertas, también.</p>
</article>"""
    return atlas_page("Preguntas frecuentes", body, "/fuentes")


def atlas_credits_page():
    items = []
    for i, key in enumerate(A.all_paintings(), 1):
        p = A.PAINTINGS[key]
        full = p.get("full_title")
        full_html = f'<p class="cr-full">Título completo: {e(full)}</p>' if full else ""
        items.append(f"""<li class="cr" id="{e(key)}">
  <div class="cr-img art-{e(key)}">{A.picture(key, e, ATLAS_SIZES_THUMB, eager=False, tall=False)}</div>
  <div class="cr-text">
    <p class="no">No. {i:02d}</p>
    <h2 class="cr-h">{e(p["artist"])}, <cite>{e(p["title"])}</cite>, {e(p["date"])}</h2>
    {full_html}
    <dl class="cr-dl">
      <div><dt>Museo</dt><dd>{e(p["museum"])}</dd></div>
      <div><dt>Se usa en</dt><dd>{e(A.USED_FOR.get(key, ""))}</dd></div>
      <div><dt>Licencia</dt><dd>{e(A.LICENCE)}</dd></div>
    </dl>
    <p class="cr-link"><a href="{e(p["url"])}" rel="noopener noreferrer" target="_blank">Ficha en el museo{ARROW}</a></p>
  </div>
</li>""")
    body = f"""<article class="credits">
<header class="credits-head">
  <h1>Créditos</h1>
  <p class="lede">Las pinturas de este sitio son de dominio público y vienen de los programas de acceso abierto
  de sus museos. Las recortamos y reducimos para la web; no las alteramos de otra forma.</p>
</header>
<ol class="cr-list">
{"".join(items)}
</ol>
<section class="prose cr-type" id="habilidades">
<h2>Habilidades y lectura del CV</h2>
<p>{e(ESCO_NOTE)} ESCO (European Skills, Competences, Qualifications and Occupations) es de la Comisión Europea,
<a href="https://esco.ec.europa.eu" rel="noopener noreferrer" target="_blank">esco.ec.europa.eu</a>, con licencia
<a href="https://creativecommons.org/licenses/by/4.0/" rel="noopener noreferrer" target="_blank">CC BY 4.0</a>.
Usamos una selección de sus etiquetas, filtradas y combinadas con términos escritos a mano; la Comisión no respalda
este servicio.</p>
<p>En <a href="{e(atlas_href("/para-ti"))}">Ofertas para ti</a>, los PDF se leen en tu navegador con pdf.js
(Mozilla, licencia <a href="/static/pdfjs/LICENSE.txt">Apache 2.0</a>), servido desde este mismo sitio.</p>{OCR_CREDIT if OCR_DIR else ""}
</section>
<section class="prose cr-type">
<h2>Tipografías</h2>
<p>Libre Caslon Display y Libre Caslon Text (Pablo Impallari), Instrument Sans (Instrument) e IBM Plex Mono (IBM),
todas con licencia SIL Open Font License 1.1, servidas desde este mismo sitio.</p>
</section>
</article>"""
    return atlas_page("Créditos: pinturas y tipografías", body, "/creditos")


def postular_page(job_id):
    """Fake door for an 'apply help' feature: /postular only counts the click (usage kind "postular")."""
    back = href("/oferta", {"id": job_id}) if job_id else atlas_href("/")
    body = ('<div class="empty empty-page"><h1>Estamos preparando esto</h1>'
            '<p>Queremos ayudarte a postular más rápido: una carta de presentación adaptada a cada oferta y una '
            'lista de tus postulaciones, todo dentro de tu navegador, sin guardar tus datos.</p>'
            '<p>Todavía no está listo. Gracias por tocar el botón: así sabemos que te serviría.</p>'
            f'<p><a href="{e(back)}">Volver a la oferta</a></p></div>')
    return atlas_page("Ayuda para postular", body, "")


def atlas_error_page(code, msg):
    body = (f'<div class="empty empty-page"><h1>{e(code)}</h1><p>{e(msg)}</p>'
            f'<p><a href="{e(atlas_href("/"))}">Ir a la búsqueda</a></p></div>')
    return atlas_page(f"{code}", body, "")


# ---------------------------------------------------------------- /empresas: which companies accept you
# A ranking of companies by visible jobs eligible for the chosen country (same rules as the search), from the
# in-memory index. Same hero and picker sentence as the home; the list swaps in place with app.js.

CO_MODE_WORD = {"remoto": "remotas", "hibrido": "híbridas", "presencial": "presenciales", "todas": ""}
CO_MODE_ONE = {"remoto": "remota", "hibrido": "híbrida", "presencial": "presencial", "todas": ""}
CO_MODE_TITLE = {"remoto": "Empresas remotas que contratan desde {p}",
                 "hibrido": "Empresas con trabajo híbrido que contratan desde {p}",
                 "presencial": "Empresas que contratan desde {p} (presencial)",
                 "todas": "Empresas que contratan desde {p}"}
CO_LEDE = ("Que una empresa sea remota no quiere decir que te acepte desde tu país. Contamos, oferta por oferta, "
           "cuántas de sus ofertas abiertas aceptan postulantes desde el tuyo.")


def _plural(n, one, many):
    return one if n == 1 else many


def company_count_line(r, f):
    mode = f.get("modalidad", "remoto")
    word = (CO_MODE_ONE if r["total"] == 1 else CO_MODE_WORD)[mode]
    ofertas = ("oferta" if r["total"] == 1 else "ofertas") + (f" {word}" if word else "")
    if "pais" in f:
        tail = _plural(r["n"], "te acepta", "te aceptan")
    else:
        tail = _plural(r["n"], "está abierta a cualquier país", "están abiertas a cualquier país")
    return f'<strong>{num(r["n"])}</strong> de {num(r["total"])} {e(ofertas)} {tail}'


def company_search_href(r, f):
    params = {}
    if "pais" in f:
        params["pais"] = f["pais"]
    mode = f.get("modalidad", "remoto")
    if mode in Q.WORKPLACES:
        params["modalidad"] = mode
    params["empresa"] = r["key"]
    return atlas_href("/", params)


def atlas_company_row(r, f, n, titles, now=None):
    name = r["name"] or r["key"].split(":", 1)[1]
    search = company_search_href(r, f)
    tops = []
    for jid in r["top"]:
        params = {"id": jid}
        if "pais" in f:
            params["pais"] = f["pais"]
        tops.append(f'<li><a href="{e(atlas_href("/oferta", params))}">{e(titles.get(jid) or "(sin título)")}</a></li>')
    wp = Q.WORKPLACE_LABEL.get(r["workplace"], "Sin dato")
    status = [f"<span>{e(wp)}</span>", f'<span>verificado {e(ago(r["seen"], now))}</span>']
    see = (f'Ver la oferta' if r["n"] == 1 else f'Ver las {num(r["n"])} ofertas')
    return f"""<li class="job co">
  <span class="no" aria-hidden="true">No. {n:03d}</span>
  <span class="tile" aria-hidden="true">{e(monogram(name))}</span>
  <div class="job-main">
    <h2 class="job-h"><a class="co-name" href="{e(search)}">{e(name)}</a></h2>
    <p class="co-count">{company_count_line(r, f)}</p>
    <ul class="co-top">{"".join(tops)}</ul>
    <p class="job-status">{"".join(status)}</p>
    <p class="co-all"><a href="{e(search)}">{see}</a></p>
  </div>
  <p class="co-n" aria-hidden="true">{num(r["n"])}</p>
</li>"""


def company_title(f, stats=None, now=None):
    """<title> and og:title: 'Empresas remotas que contratan desde Perú (verificado hoy)'."""
    mode = f.get("modalidad", "remoto")
    place = geo_es.COUNTRIES.get(f.get("pais"), "")
    if place:
        t = CO_MODE_TITLE[mode].format(p=place)
    else:
        t = {"remoto": "Empresas remotas que contratan desde cualquier país",
             "todas": "Empresas que contratan desde cualquier país"}.get(mode, CO_MODE_TITLE[mode].format(p="cualquier país"))
    dt = parse_iso((stats or {}).get("last_crawl"))
    now = now or datetime.now(timezone.utc)
    if dt and (now - dt).total_seconds() < 86400:
        t += " (verificado hoy)"
    elif dt:
        t += f" (verificado el {dt.strftime('%d/%m/%Y')})"
    return t


def company_description(f, total, rows):
    word = CO_MODE_WORD[f.get("modalidad", "remoto")]
    names = ", ".join(r["name"] for r in rows[:3] if r["name"])
    lead = f" Entre ellas {names}." if names else ""
    ofertas = f"ofertas {word}" if word else "ofertas"
    if "pais" in f:
        place = geo_es.COUNTRIES[f["pais"]]
        return (f"{num(total)} {_plural(total, 'empresa tiene', 'empresas tienen')} {ofertas} abiertas a postulantes "
                f"desde {place}.{lead} Contadas oferta por oferta en la página de empleo de cada empresa.")
    return (f"{num(total)} {_plural(total, 'empresa tiene', 'empresas tienen')} {ofertas} abiertas a postulantes "
            f"de cualquier país.{lead} Contadas oferta por oferta en la página de empleo de cada empresa.")


def company_canonical(f):
    params = {"pais": f["pais"]} if "pais" in f else {}
    if f.get("pagina", 1) > 1:
        params["pagina"] = f["pagina"]
    return SITE + href("/empresas", params)


def ld_json(obj):
    """JSON-LD as a data block: never executed (type is not JavaScript), and '<', '>' and '&' are escaped so
    no value can close the element."""
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    s = s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'<script type="application/ld+json">{s}</script>'


def company_head(f, total, rows, stats, now=None):
    """SEO and sharing tags for /empresas: description, canonical, Open Graph (the country's painting as a
    1200x630 card) and an ItemList of the companies on this page."""
    key = A.art_for_country(f.get("pais"))
    title = company_title(f, stats, now)
    desc = company_description(f, total, rows)
    canon = company_canonical(f)
    tags = [f'<meta name="description" content="{e(desc)}">', f'<link rel="canonical" href="{e(canon)}">',
            '<meta property="og:type" content="website">', '<meta property="og:site_name" content="radar empleos">',
            '<meta property="og:locale" content="es_LA">',
            f'<meta property="og:title" content="{e(title)}">', f'<meta property="og:description" content="{e(desc)}">',
            f'<meta property="og:url" content="{e(canon)}">', '<meta name="twitter:card" content="summary_large_image">']
    og = A.MANIFEST.get(key, {}).get("og")
    if og:
        tags += [f'<meta property="og:image" content="{e(SITE + A.STATIC_URL + og["file"])}">',
                 '<meta property="og:image:type" content="image/jpeg">',
                 f'<meta property="og:image:width" content="{int(og["w"])}">',
                 f'<meta property="og:image:height" content="{int(og["h"])}">',
                 f'<meta property="og:image:alt" content="{e(A.PAINTINGS[key]["alt"])}">']
    first = (f.get("pagina", 1) - 1) * Q.CO_PER_PAGE
    items = [{"@type": "ListItem", "position": first + i + 1, "name": r["name"] or r["key"],
              "url": SITE + company_search_href(r, f)} for i, r in enumerate(rows)]
    tags.append(ld_json({"@context": "https://schema.org", "@type": "ItemList", "name": title,
                         "numberOfItems": total, "itemListOrder": "https://schema.org/ItemListOrderDescending",
                         "itemListElement": items}))
    return "\n".join(tags)


def atlas_company_hero(f, key):
    countries = geo_es.country_options()
    tone = A.PAINTINGS[key]["tone"]
    keep = "".join(f'<input type="hidden" name="{k}" value="{e(f[k])}">' for k in ("modalidad", "min") if k in f)
    return f"""<section class="hero hero-short tone-{tone}" aria-label="Buscar empresas">
<div class="plate art-{e(key)}">
  {A.blur_picture(key, e)}
  {A.picture(key, e, ATLAS_SIZES_WIDE, ATLAS_SIZES_TALL, eager=True, pic_cls="sharp")}
  <form class="finder" method="get" action="/empresas" role="search">
    {keep}
    <div class="copy">
      <h1 class="picker"><label for="f-pais">Empresas que te aceptan desde</label>
        <span class="picker-box">{_select('pais', countries, f.get('pais'), 'elige un país')}</span></h1>
      <p class="lede">{e(CO_LEDE)}</p>
    </div>
    <div class="card">
      <div class="finder-row">
        <label class="sr-only" for="f-q">Palabra en el título del puesto (opcional)</label>
        <input id="f-q" type="search" name="q" value="{e(f.get('q', ''))}" maxlength="80" placeholder="Palabra en el puesto (opcional)" autocomplete="off">
        <button type="submit">Ver empresas</button>
      </div>
    </div>
  </form>
</div>
{atlas_caption(key)}
</section>"""


def atlas_company_parts(f, total, rows, titles, stats, now=None):
    """(painting key, hero html, list html): the two regions the in-place update swaps."""
    key = A.art_for_country(f.get("pais"))
    pg = f.get("pagina", 1)
    first = (pg - 1) * Q.CO_PER_PAGE
    word = CO_MODE_WORD[f.get("modalidad", "remoto")]
    ofertas = f"ofertas {word}" if word else "ofertas"
    kw = f' con «{e(f["q"])}» en el título' if "q" in f else ""
    if rows:
        listing = ('<ol class="jobs cos">' + "\n".join(atlas_company_row(r, f, first + i + 1, titles, now)
                                                     for i, r in enumerate(rows)) + "</ol>")
    else:
        listing = ('<div class="empty"><p>Ninguna empresa tiene ofertas abiertas con estos filtros.</p>'
                   '<p>Prueba otra modalidad, baja el mínimo de ofertas o quita la palabra clave.</p></div>')
    emp = _plural(total, "empresa tiene", "empresas tienen")
    if "pais" in f:
        place = e(geo_es.COUNTRIES[f["pais"]])
        head = (f'<strong>{num(total)}</strong> {emp} {e(ofertas)}{kw} que aceptan postulantes desde {place}. '
                f'Primero las que más ofertas te abren.')
    else:
        head = (f'<strong>{num(total)}</strong> {emp} {e(ofertas)}{kw} abiertas a postulantes de cualquier país. '
                f'Elige tu país arriba para ver también las que aceptan tu país o tu región.')
    last = max(1, (total + Q.CO_PER_PAGE - 1) // Q.CO_PER_PAGE)
    base = {k: v for k, v in f.items() if k != "pagina"}
    prev = nxt = ""
    if pg > 1:
        prev = f'<a class="pg-link" rel="prev" href="{e(atlas_href("/empresas", {**base, "pagina": pg - 1}))}">Anterior</a>'
    if pg < last and pg < Q.CO_MAX_PAGE:
        nxt = f'<a class="pg-link" rel="next" href="{e(atlas_href("/empresas", {**base, "pagina": pg + 1}))}">Siguiente</a>'
    nav = f'<span>{prev}</span><span class="pg">Página {pg} de {last}</span><span>{nxt}</span>'
    opts = (atlas_filter_links(f, "modalidad", "Modalidad",
                               ("Remoto", [("hibrido", "Híbrido"), ("presencial", "Presencial"), ("todas", "Todas")]),
                               "/empresas")
            + atlas_filter_links(f, "min", "Ofertas que te aceptan" if "pais" in f else "Ofertas abiertas a todos",
                                 ("1 o más", [("3", "3 o más"), ("10", "10 o más")]), "/empresas"))
    cat = f"""<section class="cat" aria-label="Empresas">
  <div class="cat-head">
    <p class="result-head" tabindex="-1">{head}</p>
    {atlas_live(stats, now)}
  </div>
  <nav class="opts" aria-label="Filtros rápidos">{opts}</nav>
  {listing}
  <nav class="pager" aria-label="Páginas">{nav}</nav>
  <p class="co-note">Cuenta solo ofertas abiertas que vimos en la página de la empresa en las últimas 72 horas.
  Una oferta te acepta si está abierta a todo el mundo, nombra tu país o nombra una región que lo incluye.
  <a href="{e(atlas_href("/fuentes"))}">Cómo lo sabemos</a>.</p>
</section>"""
    return key, atlas_company_hero(f, key), cat


def company_page(f, total, rows, titles, stats, now=None):
    key, hero, cat = atlas_company_parts(f, total, rows, titles, stats, now)
    body = f"""{hero}
<div class="sheet">
<p class="sr-only" id="anuncio" role="status" aria-live="polite"></p>
{cat}
</div>"""
    pre = A.hero_preload(key, e, ATLAS_SIZES_WIDE, ATLAS_SIZES_TALL)
    return atlas_page(company_title(f, stats, now), body, "/empresas", preload=pre,
                      head=company_head(f, total, rows, stats, now))


def company_partial(f, total, rows, titles, stats, now=None):
    """Hero and list only, for the in-place update (X-Radar-Partial: 1). See search_partial."""
    _, hero, cat = atlas_company_parts(f, total, rows, titles, stats, now)
    return f"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="robots" content="noindex">
<title>{e(company_title(f, stats, now))}</title>
</head>
<body>
{hero}
{cat}
</body>
</html>"""


def sitemap_xml(countries, lastmod=None):
    """/sitemap.xml: the home, the company ranking and one ranking page per country with eligible jobs."""
    day = (parse_iso(lastmod) or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    urls = [SITE + "/", SITE + "/empresas"] + [SITE + href("/empresas", {"pais": c}) for c in countries]
    body = "".join(f"<url><loc>{html.escape(u)}</loc><lastmod>{day}</lastmod></url>\n" for u in urls)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + body + "</urlset>\n")


def robots_txt():
    return ("User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /panel\nDisallow: /modo\nDisallow: /ir\nDisallow: /postular\n"
            f"\nSitemap: {SITE}/sitemap.xml\n")


# ---------------------------------------------------------------- /para-ti: offers that fit a CV
# The CV is read in the browser (static/parati.*.js with the JS port of engine/skillmatch.py); only an anonymous
# profile of taxonomy ids reaches POST /api/para-ti, which answers match_partial(): the same escaped markup style
# as the search results. The page itself carries no profile data.

PARATI_ART = "church-twilight"
PARATI_TITLE = "Ofertas para ti: encuentra las que encajan con tu CV"
PRIVACY = ("Tu CV no sale de tu computadora: lo leemos en tu navegador y solo usamos las habilidades que tú "
           "confirmas.")
MATCH_LABEL = {"alto": "Encaje alto", "medio": "Encaje medio", "bajo": "Encaje bajo"}
MATCH_LANGS = (("lang_es", "Español"), ("lang_en", "Inglés"), ("lang_pt", "Portugués"), ("lang_fr", "Francés"),
               ("lang_de", "Alemán"), ("lang_it", "Italiano"), ("lang_nl", "Neerlandés"))


def parati_page(taxo=None):
    key = PARATI_ART
    tone = A.PAINTINGS[key]["tone"]
    countries = geo_es.country_options()
    lvl = [("", "Sin indicar")] + level_options()
    lvl_opts = "".join(f'<option value="{e(k)}">{e(v)}</option>' for k, v in lvl)
    langs = "".join(f'<label class="chk"><input type="checkbox" name="l" value="{e(v)}"><span>{e(t)}</span></label>'
                    for v, t in MATCH_LANGS)
    off = "" if taxo is not None and SKILLMATCH_JS and PARATI_JS and MATCH_JSON and CVREAD_JS else " data-off=\"1\""
    ocr = f' data-ocr="{e(OCR_DIR)}"' if OCR_DIR else ""
    accept = CV_ACCEPT + (CV_ACCEPT_IMG if OCR_DIR else "")
    kinds = "PDF, Word o una foto del CV" if OCR_DIR else "PDF o Word"
    hero = f"""<section class="hero hero-short tone-{tone}" aria-label="Ofertas para ti">
<div class="plate art-{e(key)}">
  {A.blur_picture(key, e)}
  {A.picture(key, e, ATLAS_SIZES_WIDE, ATLAS_SIZES_TALL, eager=True, pic_cls="sharp")}
  <div class="finder pt-finder">
    <div class="copy">
      <h1 class="picker pt-h">Ofertas para ti <span class="pt-beta">beta</span></h1>
      <p class="lede">Suelta tu CV y te mostramos las ofertas que encajan contigo.</p>
    </div>
    <div class="card pt-card">
      <noscript><p class="pt-nojs">Esta página necesita JavaScript para leer tu CV en tu navegador.
      <a href="{e(atlas_href("/"))}">Usa la búsqueda normal</a>.</p></noscript>
      <div class="pt-drop" id="pt-drop" hidden data-tax="{e(MATCH_JSON)}" data-read="{e(CVREAD_JS)}" data-pdf="{e(PDF_JS)}" data-worker="{e(PDF_WORKER)}"{ocr}{off}>
        <input type="file" id="pt-file" class="sr-only" accept="{e(accept)}">
        <label for="pt-file" class="pt-zone" id="pt-zone">
          <span class="pt-zone-h">Suelta tu CV aquí</span>
          <span class="pt-zone-s">o <span class="pt-pick">elige un archivo</span>. {e(kinds)}, hasta 10 MB.</span>
        </label>
        <p class="pt-saved" id="pt-saved" hidden>Recuperamos tu perfil guardado en este navegador.
          <button type="button" class="pt-saved-clear" id="pt-saved-clear">Borrar</button></p>
        <label class="pt-remember"><input type="checkbox" id="pt-remember" checked>
          Recordar mi perfil (30 días)</label>
        <p class="pt-msg" id="pt-msg" role="status" aria-live="polite"></p>
        <details class="pt-paste">
          <summary>Pegar el texto del CV</summary>
          <label class="sr-only" for="pt-text">Texto de tu CV</label>
          <textarea id="pt-text" rows="7" maxlength="60000" placeholder="Pega aquí el texto de tu CV"></textarea>
          <button type="button" id="pt-read">Leer texto</button>
        </details>
        <p class="pt-privacy">{e(PRIVACY)}</p>
      </div>
    </div>
  </div>
</div>
{atlas_caption(key)}
</section>"""
    body = f"""{hero}
<div class="sheet">
<section class="pt-profile" id="pt-profile" aria-labelledby="pt-profile-h" hidden>
  <div class="cat-head">
    <h2 class="pt-sec-h" id="pt-profile-h">Tu perfil</h2>
    <p class="live">Corrige lo que haga falta: los resultados se actualizan solos.</p>
  </div>
  <div class="pt-grid">
    <div class="pt-block">
      <h3 class="pt-k" id="pt-sk-h">Habilidades <span class="pt-n" id="pt-sk-n"></span></h3>
      <ul class="chips" id="pt-skills" aria-labelledby="pt-sk-h"></ul>
      <div class="combo">
        <label class="sr-only" for="pt-add-skill">Agregar habilidad</label>
        <input id="pt-add-skill" type="text" role="combobox" aria-expanded="false" aria-controls="pt-skill-list" aria-autocomplete="list" placeholder="Agregar habilidad" autocomplete="off" maxlength="60">
        <ul class="combo-list" id="pt-skill-list" role="listbox" aria-label="Habilidades sugeridas" hidden></ul>
      </div>
    </div>
    <div class="pt-block">
      <h3 class="pt-k" id="pt-ti-h">Cargos</h3>
      <ul class="chips" id="pt-titles" aria-labelledby="pt-ti-h"></ul>
      <div class="combo">
        <label class="sr-only" for="pt-add-title">Agregar cargo</label>
        <input id="pt-add-title" type="text" role="combobox" aria-expanded="false" aria-controls="pt-title-list" aria-autocomplete="list" placeholder="Agregar cargo" autocomplete="off" maxlength="60">
        <ul class="combo-list" id="pt-title-list" role="listbox" aria-label="Cargos sugeridos" hidden></ul>
      </div>
    </div>
    <div class="pt-block">
      <h3 class="pt-k" id="pt-ar-h">Áreas</h3>
      <ul class="chips" id="pt-areas" aria-labelledby="pt-ar-h"></ul>
      <label class="sr-only" for="pt-add-area">Agregar área</label>
      {area_select(None, sid="pt-add-area", name="", empty_label="Agregar área")}
    </div>
    <div class="pt-fields">
      <label class="field"><span>Postulo desde</span>{_select('pais', countries, None, 'elige un país').replace('id="f-pais"', 'id="pt-pais"')}</label>
      <label class="field"><span>{e(LEVEL_FILTER_LABEL)}</span><select id="pt-nivel">{lvl_opts}</select></label>
      <label class="field"><span>Años de experiencia</span><input id="pt-years" type="number" inputmode="numeric" min="0" max="60" placeholder="Sin indicar"></label>
      <label class="field"><span>Modalidad</span><select id="pt-mod"><option value="">Todas</option><option value="remoto">Remoto</option><option value="hibrido">Híbrido</option><option value="presencial">Presencial</option></select></label>
    </div>
    <fieldset class="pt-langs" id="pt-langs"><legend>Idiomas en los que puedes trabajar</legend>{langs}</fieldset>
  </div>
  <p class="pt-actions"><button type="button" class="pt-clear" id="pt-clear">Borrar mi perfil</button></p>
</section>
<p class="sr-only" id="anuncio" role="status" aria-live="polite"></p>
<section class="cat pt-cat" id="pt-results" aria-label="Ofertas para ti" hidden></section>
</div>"""
    pre = A.hero_preload(key, e, ATLAS_SIZES_WIDE, ATLAS_SIZES_TALL)
    return atlas_page(PARATI_TITLE, body, "/para-ti", preload=pre,
                      head='<meta name="description" content="Sube tu CV y mira las ofertas abiertas que encajan '
                           'contigo, con el porqué de cada una. Tu CV se lee en tu navegador y no sale de tu computadora.">')


def _names(ids, labels, limit, lower=False):
    names = [labels[i].lower() if lower else labels[i] for i in ids]
    if len(names) > limit:
        return ", ".join(names[:limit]) + f" y {len(names) - limit} más"
    return ", ".join(names)


def match_why(r, taxo):
    """The plain explanation lines for one result (escaped)."""
    out = []
    m, asked = r["matched"], r["asked"]
    if asked:
        word = "habilidad" if asked == 1 else "habilidades"
        line = f"Coinciden <strong>{len(m)} de {asked}</strong> {word} que pide"
        if m:
            line += f": {e(_names(m, taxo.label, 6))}"
        out.append(f'<p class="why">{line}.</p>')
    elif r["matched_nice"]:
        out.append(f'<p class="why">Tienes {len(r["matched_nice"])} de sus habilidades deseables: '
                   f'{e(_names(r["matched_nice"], taxo.label, 6))}.</p>')
    else:
        out.append('<p class="why">La oferta no detalla habilidades; coincide el cargo.</p>'
                   if r["title"] == "exact" else '<p class="why">La oferta casi no detalla habilidades.</p>')
    # at most 3: the languages the ad requires first, then the rarest required skills (broad ones never listed)
    miss = ([f"{taxo.label[x].lower()} (requisito)" for x in r["missing_lang"]]
            + [f"{taxo.label[x]} (requisito)" for x in r["missing"]])[:3]
    if miss:
        out.append(f'<p class="why why-miss">Te falta: {e(", ".join(miss))}.</p>')
    if r.get("years_min") is not None:
        out.append(f'<p class="why why-miss">Pide {int(r["years_min"])} años de experiencia o más.</p>')
    rel = r.get("area_rel")
    if rel in AREA_WHY and r.get("job_area"):
        out.append(f'<p class="why">Área: {e(AREAS.label(r["job_area"]))}, {AREA_WHY[rel]}.</p>')
    return "".join(out)


AREA_WHY = {"spec": "la misma de tu perfil", "area": "tu misma área", "near": "relacionada con la tuya"}


def match_row(r, j, prof, taxo, n, now=None):
    params = {"id": j["id"]}
    if prof.pais:
        params["pais"] = prof.pais
    co = j.get("company_name") or ""
    meta = [f"<span>{e(co)}</span>"] if co else []
    if (j.get("workplace") or "unknown") != "unknown":
        meta.append(f'<span>{e(Q.WORKPLACE_LABEL.get(j["workplace"], j["workplace"]))}</span>')
    sal = salary(j)
    if sal:
        meta.append(f"<span>{e(sal)}</span>")
    fresh = j.get("posted_at") or j.get("first_seen")
    meta.append(f'<span class="m-age">{e(ago(fresh, now))}</span>')
    scope = j.get("eligibility_scope") or "unknown"
    if scope == "global":
        who = "Postulan desde cualquier país"
    elif scope == "unknown":
        who = "La oferta no dice desde dónde postular"
    else:
        who = f"Postulan desde {place_names(j)}"
    note = match_note(j, prof.pais) if scope not in ("global", "unknown") else ""
    quote = (j.get("evidence_quotes") or [""])[0]
    quote_html = f'<p class="job-q">“{e(quote[:240])}”</p>' if quote else ""
    lab = r["label"]
    return f"""<li class="job pt-job">
  <span class="no" aria-hidden="true">No. {n:03d}</span>
  <span class="tile" aria-hidden="true">{e(monogram(co))}</span>
  <div class="job-main">
    <p class="fit fit-{e(lab)}">{e(MATCH_LABEL[lab])}</p>
    <h2 class="job-h"><a class="job-title" href="{e(atlas_href("/oferta", params))}">{e(j.get("title") or "(sin título)")}</a></h2>
    <p class="job-meta">{"".join(meta)}</p>
    {match_why(r, taxo)}
    <p class="job-who"><span>{e(who)}</span>{f'<span class="inc">{e(note)}</span>' if note else ""}</p>
    {quote_html}
    {status_line(j, now)}
  </div>
  <p class="job-when"><time datetime="{e(fresh)}">{e(ago(fresh, now))}</time></p>
</li>"""


def _pt_opts(prof, lang_ids):
    """Quick filters as buttons (the state lives in the page script, not in the URL)."""
    def group(key, label, cur, options):
        btns = "".join(f'<button type="button" class="opt" data-k="{e(key)}" data-v="{e(v)}" '
                       f'aria-pressed="{"true" if (cur or "") == v else "false"}">{e(t)}</button>' for v, t in options)
        return (f'<div class="opt-group" role="group" aria-label="{e(label)}"><span class="opt-k">{e(label)}</span>'
                f'{btns}</div>')
    langs = dict(MATCH_LANGS)
    lang_opts = [("", "Todos")] + [(x[5:], langs[x]) for x, _ in MATCH_LANGS if x in lang_ids]
    out = group("m", "Modalidad", prof.modalidad, [("", "Todas"), ("remoto", "Remoto"), ("hibrido", "Híbrido"),
                                                   ("presencial", "Presencial")])
    out += group("f", "Publicada", prof.fresco, [("", "Cuando sea"), ("24h", "24 horas"), ("3d", "3 días"),
                                                 ("7d", "7 días")])
    if len(lang_opts) > 2:
        out += group("i", "Idioma de la oferta", prof.idioma, lang_opts)
    return out


def match_partial(prof, total, shown, page, jobs, taxo, now=None):
    """POST /api/para-ti answer: a minimal document whose .cat section the page script moves into place."""
    lang_ids = {taxo.skill_ids[x] for x in prof.langs}
    first = (prof.pagina - 1) * 25
    rows = [match_row(r, jobs[r["id"]], prof, taxo, first + i + 1, now) for i, r in enumerate(page) if r["id"] in jobs]
    place = geo_es.COUNTRIES.get(prof.pais) if prof.pais else None
    where = f" que aceptan postulantes desde {e(place)}" if place else " abiertas a cualquier país"
    if rows:
        listing = '<ol class="jobs">' + "\n".join(rows) + "</ol>"
        head = (f'<strong>{num(total)}</strong> ofertas{where} tienen algo en común con tu perfil. '
                f'Primero las que mejor encajan.')
    else:
        listing = ('<div class="empty"><p>No encontramos ofertas abiertas que encajen con tu perfil y estos filtros.</p>'
                   '<p>Prueba quitar filtros, agregar habilidades o revisar el país desde el que postulas.</p></div>')
        head = f'<strong>0</strong> ofertas{where} encajan con tu perfil.'
    pages = max(1, (shown + 24) // 25)
    nav = ""
    if pages > 1:
        prev = (f'<button type="button" class="pg-link" data-pg="{prof.pagina - 1}">Anterior</button>'
                if prof.pagina > 1 else "")
        nxt = (f'<button type="button" class="pg-link" data-pg="{prof.pagina + 1}">Siguiente</button>'
               if prof.pagina < pages else "")
        nav = (f'<nav class="pager" aria-label="Páginas"><span>{prev}</span>'
               f'<span class="pg">Página {prof.pagina} de {pages}</span><span>{nxt}</span></nav>')
    hint = ("" if place else '<p class="co-hint pt-hint">Elige el país desde el que postulas para ver también las '
            'ofertas que aceptan tu país o tu región.</p>')
    cat = f"""<section class="cat pt-cat" id="pt-results" aria-label="Ofertas para ti">
  <div class="cat-head">
    <p class="result-head" tabindex="-1">{head}</p>
    <p class="live">Encaje según tus habilidades, cargo, área, nivel e idiomas</p>
  </div>
  <nav class="opts" aria-label="Filtros rápidos">{_pt_opts(prof, lang_ids)}</nav>
  {hint}
  {listing}
  {nav}
  <p class="co-note"><a href="{e(atlas_href("/fuentes"))}#encaje">Cómo calculamos el encaje</a></p>
</section>"""
    return f"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="robots" content="noindex">
<title>Ofertas para ti</title>
</head>
<body>
{cat}
</body>
</html>"""


def match_message(msg):
    """A short answer for /api/para-ti errors, in the same fragment shape (the page shows its text)."""
    return f"""<!doctype html>
<html lang="es">
<head><meta charset="utf-8"><meta name="robots" content="noindex"><title>Ofertas para ti</title></head>
<body><p class="pt-error">{e(msg)}</p></body>
</html>"""
