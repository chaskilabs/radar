"""Trust and quality pass: language, scam signals and ghost-job labels per open job.

    python quality.py --db data/jobs.db            # incremental: jobs new or changed since the last run
    python quality.py --db data/jobs.db --all      # every open job
    python quality.py --db data/jobs.db --since 2026-12-03T00:00:00Z

Writes only its own tables (job_quality, quality_meta); never touches jobs, job_sources or companies.
Short transactions with busy_timeout, so a crawl can write at the same time.

- lang: stopword-frequency classifier over title + first 1500 chars (es en pt de fr it nl pl sv),
  'und' when unsure.
- scam_score / scam_reasons: weighted signals (trust_rules.SCAM_WEIGHTS), each with the snippet that
  fired it. hidden=1 only at high confidence: a critical signal, or score >= HIDE_SCORE from at
  least two distinct signals.
- ghost / ghost_reasons: a LABEL for users, never hides. Open more than 60 days, posted more than
  90 days ago, reposted 3+ times within 120 days (same company + title + location, distinct days),
  or an evergreen "talent pool" listing.

Job text is untrusted data: only fixed regexes run over it; nothing in it is followed.
"""
import argparse
import datetime as _dt
import hashlib
import json
import re
import sqlite3
import sys
import unicodedata
import time
from urllib.parse import urlsplit

import trust_rules as R
from textutil import norm_company, norm_title

BATCH = 2000
LANG_CHARS = 1500

SCHEMA = """
CREATE TABLE IF NOT EXISTS job_quality (
  job_id TEXT PRIMARY KEY,
  lang TEXT,
  scam_score INTEGER,
  scam_reasons TEXT,      -- JSON list of {code, weight, snippet}
  ghost INTEGER,
  ghost_reasons TEXT,     -- JSON list of {code, ...}
  hidden INTEGER,
  checked_at TEXT,
  text_fp TEXT            -- sha1 of the text fields the text rules read; skip them when unchanged
);
CREATE INDEX IF NOT EXISTS job_quality_hidden ON job_quality(hidden);
CREATE INDEX IF NOT EXISTS job_quality_lang ON job_quality(lang);
CREATE TABLE IF NOT EXISTS quality_meta (key TEXT PRIMARY KEY, value TEXT);
"""


# ============================================================================================
# Language detection

_STOP = {
    "en": "the and of to in a is for with you we our will be are on as at your this that or an have "
          "from by it can who what about their they all more us has not but its work team experience "
          "skills role about across strong help including",
    "es": "el la los las de del y en que por para con una un es se su sus al como más o nuestro nuestra "
          "equipo experiencia trabajo somos buscamos tu tus será lo ser desarrollo empresa clientes "
          "nuestros nuestras te este esta también conocimientos requisitos",
    "pt": "o os as de da do das dos e em que para com uma um é se seu sua ao como mais ou nosso nossa "
          "equipe experiência trabalho somos buscamos você não na no nas nos pelo pela será ser "
          "desenvolvimento empresa clientes também conhecimento requisitos vaga",
    "de": "der die das und in zu den von mit für ist ein eine auf dem des sich wir sie du ihr bei als "
          "auch werden nicht oder dein deine unser unsere erfahrung über einen einer im zur zum "
          "aufgaben kenntnisse dich dir uns sowie",
    "fr": "le la les de des et en du un une pour que qui dans est sur au avec vous nous par plus votre "
          "notre ou ce sont être aux équipe expérience vos nos poste travail entreprise également "
          "connaissances profil",
    "it": "il lo la le gli i di del della e in che per con un una è sono al alla dei delle come più "
          "tua nostro nostra esperienza lavoro siamo ricerchiamo nel nella degli anche azienda "
          "conoscenza requisiti",
    "nl": "de het een en van in is op te voor met dat zijn je we wij jouw ons onze bij als ook niet om "
          "naar of er heb hebt werk ervaring jij wat hebben wordt deze kennis functie bent",
    "pl": "i w na z do się nie że jest to oraz dla jak od po przez lub jako są będzie pracy "
          "doświadczenie twoje nasz nasze zespół oferujemy wymagania ze we za pracę umiejętności "
          "znajomość firmy",
    "sv": "och i att det som en på är av för med till den har vi du inte om ett eller vår våra dig din "
          "ditt kommer arbete erfarenhet hos samt ska vill kunskap tjänsten",
    # guard profile: Danish / Norwegian are not supported and otherwise read as Swedish; a win here
    # returns 'und'
    "da_no": "og ikke deg dere være også hvis hvor blir bliver meget af jeg hos oss vår våre stillingen "
             "erfaring arbeid arbejde søker søger kunnskap på av vi som den du er at med til har det "
             "en kan vil",
    # guard profile: Czech / Slovak otherwise read as Polish
    "cs_sk": "je pro nebo které který která jsme budeš při také naše náš naši jejich bude když tým "
             "práce zkušenosti nabízíme hledáme alebo ktorý sme",
}
_GUARDS = {"da_no", "cs_sk"}
LANGS = tuple(_STOP)
_WORDS = {}
for _lang, _ws in _STOP.items():
    for _w in set(_ws.split()):
        if len(_w) < 2:   # "a", "i", "w", "e" collide with (m/w/d) markers, initials and list bullets
            continue
        _WORDS.setdefault(_w, []).append(_lang)
# a word shared by k languages counts 1/k for each
_WEIGHT = {w: (tuple(ls), 1.0 / len(ls)) for w, ls in _WORDS.items()}

_CHAR_HINTS = {"ñ": ("es",), "¿": ("es",), "¡": ("es",), "ã": ("pt",), "õ": ("pt",), "ç": ("pt", "fr"),
               "ß": ("de",), "ü": ("de",), "ä": ("de", "sv"), "ö": ("de", "sv"), "å": ("sv", "da_no"),
               "ł": ("pl",), "ą": ("pl",), "ę": ("pl",), "ś": ("pl",), "ż": ("pl",), "ź": ("pl",),
               "ć": ("pl",), "ń": ("pl",), "è": ("fr", "it"), "ê": ("fr", "pt"), "â": ("fr", "pt"),
               "î": ("fr",), "û": ("fr",), "ë": ("fr", "nl"), "ì": ("it",), "ò": ("it",),
               "ø": ("da_no",), "æ": ("da_no",), "ě": ("cs_sk",), "ř": ("cs_sk",), "ů": ("cs_sk",),
               "č": ("cs_sk",), "ď": ("cs_sk",), "ť": ("cs_sk",), "ľ": ("cs_sk",)}
_TITLE_MARKS = [
    (re.compile(r"\((?:m|w|d)\s*/\s*(?:w|m)\s*/\s*(?:d|x)\)|\bm/w/d\b|\bw/m/d\b|\(all genders\)|\(gn\)", re.I), "de"),
    (re.compile(r"\(\s*h\s*/\s*f\s*\)|\(\s*f\s*/\s*h\s*\)|\bh/f\b|\(h/f/x\)", re.I), "fr"),
    (re.compile(r"\(\s*m\s*/\s*v\s*(?:/\s*x)?\s*\)", re.I), "nl"),
    (re.compile(r"\(\s*k\s*/\s*m\s*\)|\(\s*m\s*/\s*k\s*\)", re.I), "pl"),
]
_TOKEN = re.compile(r"[^\W\d_]+", re.UNICODE)
MIN_SCORE = 3.0
MIN_RATIO = 1.6


def detect_lang(title, description):
    """ISO-639-1 code (es en pt de fr it nl pl sv), or 'und' when unsure. Pure function, no I/O."""
    text = ((title or "") + "\n" + (description or "")[:LANG_CHARS]).lower()
    scores = dict.fromkeys(LANGS, 0.0)
    for tok in _TOKEN.findall(text):
        hit = _WEIGHT.get(tok)
        if hit:
            for lang in hit[0]:
                scores[lang] += hit[1]
    for ch, langs in _CHAR_HINTS.items():
        n = text.count(ch)
        if n:
            for lang in langs:
                scores[lang] += min(n, 10) * 0.5 / len(langs)
    for rx, lang in _TITLE_MARKS:
        if title and rx.search(title):
            scores[lang] += 3.0
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    (best, s1), (_, s2) = ranked[0], ranked[1]
    if s1 < MIN_SCORE or s1 < MIN_RATIO * s2 or best in _GUARDS:
        return "und"
    return best


# ============================================================================================
# Hosts

def host_of(url):
    try:
        h = (urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def _suffix_match(host, table):
    if not host:
        return None
    parts = host.split(".")
    for i in range(len(parts) - 1):
        cand = ".".join(parts[i:])
        if cand in table:
            return cand
    return None


def registrable(host):
    """example.co.uk for jobs.example.co.uk (small built-in suffix list, no network)."""
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in R.TWO_LEVEL_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _fold(s):
    """ASCII fold: Börjessons -> borjessons, Playﬂy -> playfly."""
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()


def _alnum(s):
    return re.sub(r"[^a-z0-9]+", "", _fold(s))


_GENERIC_WORDS = {"group", "jobs", "careers", "career", "company", "labs", "global", "international", "services",
                  "solutions", "systems", "technologies", "technology", "health", "the", "and", "gmbh", "inc"}


def company_owns_host(host, slug, company_name, website=None):
    """True when the host is recognisably the company's own domain: its registrable label matches
    the board slug, the normalised company name, or the website stored in companies."""
    if not host:
        return False
    reg = registrable(host)
    if website and host_of(website) and registrable(host_of(website)) == reg:
        return True
    keys = {_alnum(slug), norm_company(_fold(company_name))}
    keys |= {_alnum(p) for p in re.split(r"[-_.\s]+", (slug or "").lower()) if len(p) >= 4}
    words = [w for w in re.split(r"[^a-z0-9]+", _fold(company_name)) if w]
    keys |= {w for w in words if len(w) >= 4 and w not in _GENERIC_WORDS}
    if len(words) >= 2:
        keys.add("".join(w[0] for w in words))   # Connor, Clark & Lunn Financial Group -> cclfg
    keys.discard("")
    # every label left of the public suffix, with career-site prefixes removed (werkenbij.sdu.nl)
    labels = [_alnum(_CAREER_PREFIX.sub("", l)) for l in host[:-len(reg)].split(".") + [reg.split(".")[0]]]
    for label in labels:
        if len(label) < 2:
            continue
        for k in keys:
            if len(k) < 2:
                continue
            if k == label or (len(k) >= 4 and k in label) or (len(label) >= 4 and label in k)                     or (len(label) >= 3 and (k.startswith(label) or k.endswith(label))):
                return True
    return False


_CAREER_PREFIX = re.compile(r"^(werkenbij|werkenvoor|careers?|karriere|jobs?|vacatures|empleo|empleos|"
                            r"trabajaen|trabajaconnosotros|vagas|apply|talent|join)", re.I)


# ============================================================================================
# Scam signals

_I = re.IGNORECASE
# sentence-level guards: a disclaimer ("we will never ask you to pay") is not a scam
_WARNING = re.compile(
    r"\b(never|nunca|jam[aá]s|won'?t|will not|do not|don'?t|does not|doesn'?t|not|sin|sem|n[aã]o|nem|"
    r"no (?:te |le |les |se |lo )?(?:pedimos|pediremos|cobramos|cobraremos|solicitamos|solicitaremos|requerimos|"
    r"requiere|charge|fees?|cost|payment)|"
    r"free of charge|gratuit[oa]?|gr[aá]tis|scam|scams|fraud|fraudulent|fraudulento|phishing|beware|"
    r"impersonat\w*|estafa\w*|fraude\w*|golpe\w*|legitimate|leg[ií]tim\w+|suspicious|sospechos\w+|"
    r"official channels?|canales oficiales|canais oficiais)\b", _I)
_BENEFIT = re.compile(
    r"\b(reimburs\w*|reembols\w*|we (cover|pay)|covered|cubrimos|cubre|pagamos|subsid\w*|stipend|"
    r"allowance|benefits?|beneficios?|benef[ií]cios?|perks?|gym|gimnasio|academia|tuition|"
    r"matr[ií]cula|budget|presupuesto|or[cç]amento|company[- ]paid|paid by the company|a cargo de la empresa)\b", _I)
_PRODUCT = re.compile(
    r"\b(api|apis|business|integrat\w*|integra[cç]\w*|platform\w*|plataforma\w*|customers?|clients?|"
    r"clientes?|users?|usuarios?|usu[aá]rios?|bots?|chatbots?|channels?|canal(es)?|canais|sdk|cloud|"
    r"campaigns?|campa[ñn]as?|marketing|messaging|conversational|conversacional|automation|"
    r"automatizaci\w+|automa[cç]\w+|crm|omnichannel|omnicanal|templates?|meta|twilio|product|"
    r"producto|produto|features?|leads?|ventas por|sales via)\b", _I)
_CANDIDATE = re.compile(
    r"\b(cv|c\.v\.|resume|r[eé]sum[eé]|curr[ií]cul\w*|hoja de vida|apply|application|applicants?|"
    r"candidat\w*|postula\w*|post[uú]late|interested|interesad[oa]s?|interessad[oa]s?|vaga|vacante|"
    r"recruit\w*|reclutador\w*|recrutador\w*|hr|rrhh|rh|hiring|contrataci[oó]n|interview|entrevista)\b", _I)

_RX = {
    "fee_to_apply": [
        re.compile(r"\b(?:you|candidates?|applicants?|trainees?|the candidate)\s+(?:will\s+|must\s+|are required to\s+|"
                   r"need to\s+|have to\s+|should\s+|is required to\s+)?(?:pay|deposit)\b[^.\n]{0,40}?"
                   r"\b(?:application|registration|processing|training|onboarding|enrol?ment|placement|"
                   r"interview|background check|starter)\s+fees?\b", _I),
        re.compile(r"\b(?:pay|paying)\s+(?:a|an|the)\s+(?:small\s+|one[- ]time\s+|refundable\s+|non[- ]refundable\s+)?"
                   r"(?:application|registration|processing|training|onboarding|placement)\s+fee\b", _I),
        re.compile(r"\b(?:application|registration|placement|training|enrol?ment)\s+fee\s*(?:of|is|:)?\s*"
                   r"(?:[$€£₹]|usd|eur|gbp|r\$|s/\.?|mxn|cop|ars|clp|pen)\s?\d", _I),
        re.compile(r"\b(?:refundable|one[- ]time)\s+(?:registration|application|training)\s+fee\b", _I),
        re.compile(r"\b(?:debes|deber[aá]s|deber[aá]|debe|tienes que|tendr[aá]s que|se requiere|requiere|"
                   r"es necesario|hay que)\s+(?:pagar|abonar|depositar|cubrir)\b[^.\n]{0,40}?"
                   r"\b(?:inscripci[oó]n|registro|postulaci[oó]n|capacitaci[oó]n|curso|kit|material)\b", _I),
        re.compile(r"\b(?:pago|cuota|costo|coste|tarifa|abono)\s+(?:[uú]nico\s+)?(?:de|por)\s+"
                   r"(?:inscripci[oó]n|registro|postulaci[oó]n)\b", _I),
        re.compile(r"\b(?:voc[eê] precisa|[eé] necess[aá]rio|precisa|dever[aá]|deve)\s+(?:pagar|depositar)\b"
                   r"[^.\n]{0,40}?\b(?:inscri[cç][aã]o|cadastro|treinamento|curso|kit|material)\b", _I),
        re.compile(r"\b(?:taxa|pagamento)\s+(?:[uú]nic[oa]\s+)?(?:de|da|do)\s+(?:inscri[cç][aã]o|cadastro)\b", _I),
    ],
    "starter_kit": [
        re.compile(r"\b(?:purchase|buy)\s+(?:a|the|your|our)?\s*(?:starter|start-up|startup|welcome|business|"
                   r"sales|training)\s+(?:kit|package|pack)\b", _I),
        re.compile(r"\bstarter kit\b[^.\n]{0,30}(?:[$€£]\s?\d|\d+\s?(?:usd|eur|dollars))", _I),
        re.compile(r"\b(?:purchase|buy)\s+(?:the\s+)?(?:equipment|software|supplies)\s+from\s+(?:our|the|a)\s+"
                   r"(?:approved\s+|designated\s+|preferred\s+|certified\s+)?vendor\b", _I),
        re.compile(r"\b(?:comprar|compra|adquirir|adquiere|adquieras)\s+(?:el|tu|un|su|nuestro)?\s*"
                   r"(?:kit|paquete)\s+(?:de\s+)?(?:inicio|arranque|bienvenida|emprendedor|ventas)\b", _I),
        re.compile(r"\b(?:comprar|adquirir|adquira|compre)\s+(?:o|um|seu)?\s*kit\s+(?:inicial|de\s+in[ií]cio|"
                   r"de\s+vendas|do\s+revendedor)\b", _I),
    ],
    "giftcard_payment": [
        re.compile(r"\b(?:buy|purchase|send|get)\b[^.\n]{0,30}\b(?:gift ?cards?|itunes cards?|google play cards?|"
                   r"steam cards?)\b", _I),
        re.compile(r"\b(?:pay|paid|payment)\b[^.\n]{0,20}\b(?:with|via|in|using|through)\s+(?:itunes|google play|"
                   r"amazon|steam|gift)\s?cards?\b", _I),
        re.compile(r"\b(?:comprar|compra|enviar|env[ií]a)\b[^.\n]{0,30}\btarjetas? (?:de regalo|regalo|gift)\b", _I),
        re.compile(r"\b(?:comprar|compre|enviar|envie)\b[^.\n]{0,30}\b(?:cart[aã]o|cart[oõ]es)[- ]presente\b", _I),
    ],
    "check_cashing": [
        re.compile(r"\b(?:deposit|cash)\b[^.\n]{0,30}\b(?:check|cheque)s?\b[^.\n]{0,80}\b(?:wire|transfer|send|"
                   r"forward)\b[^.\n]{0,30}\b(?:funds|money|balance|remaining|rest|difference|amount)\b", _I),
        re.compile(r"\bsend you a (?:check|cheque)\b[^.\n]{0,80}\b(?:buy|purchase|equipment|supplies|vendor)\b", _I),
        re.compile(r"\b(?:depositar|cobrar)\b[^.\n]{0,30}\bcheques?\b[^.\n]{0,80}\b(?:transferir|enviar|giro)\b", _I),
        re.compile(r"\b(?:depositar|descontar)\b[^.\n]{0,30}\bcheques?\b[^.\n]{0,80}\b(?:transferir|enviar|pix)\b", _I),
    ],
    "reshipping": [
        re.compile(r"\b(?:receiv\w+|accept\w*)\b[^.\n]{0,40}\b(?:packages|parcels|shipments|merchandise)\b[^.\n]{0,60}"
                   r"\b(?:at|in|from) (?:your|their|his|her) (?:home|residence|house|apartment|address)\b", _I),
        re.compile(r"\b(?:at|from) (?:your|their) (?:home|residence|house|apartment)\b[^.\n]{0,60}\b(?:re-?ship\w*|"
                   r"forward\w*|re-?label\w*|repackag\w*)\b[^.\n]{0,30}\b(?:packages|parcels|items|merchandise)\b", _I),
        re.compile(r"\b(?:package|parcel) (?:forwarding|reshipping|re-shipping)\b[^.\n]{0,60}\b(?:from|at) "
                   r"(?:home|your home)\b", _I),
        re.compile(r"\brecibir\b[^.\n]{0,30}\b(?:paquetes|encomiendas|env[ií]os)\b[^.\n]{0,40}\ben (?:tu|su) "
                   r"(?:casa|domicilio|hogar)\b", _I),
        re.compile(r"\breceber\b[^.\n]{0,30}\b(?:pacotes|encomendas|mercadorias)\b[^.\n]{0,40}\bem (?:sua )?casa\b", _I),
    ],
    "crypto_payment": [
        re.compile(r"\b(?:send|deposit|transfer|pay|invest|recharge|top[- ]?up)\b[^.\n]{0,40}\b(?:bitcoin|btc|usdt|"
                   r"tether|crypto(?:currency)?|ethereum)\b[^.\n]{0,60}\b(?:upfront|in advance|first|to (?:start|begin|"
                   r"activate|unlock|receive|withdraw)|your own (?:money|funds)|commission|tasks?)\b", _I),
        re.compile(r"\b(?:depositar|enviar|pagar|invertir|recargar)\b[^.\n]{0,40}\b(?:bitcoin|usdt|cripto\w*)\b"
                   r"[^.\n]{0,60}\b(?:por adelantado|primero|para (?:empezar|comenzar|activar|desbloquear|retirar|"
                   r"recibir)|comisi[oó]n|tareas)\b", _I),
        re.compile(r"\b(?:depositar|enviar|pagar|investir|recarregar)\b[^.\n]{0,40}\b(?:bitcoin|usdt|cripto\w*)\b"
                   r"[^.\n]{0,60}\b(?:antecipad\w+|primeiro|para (?:come[cç]ar|ativar|desbloquear|sacar|receber)|"
                   r"comiss[aã]o|tarefas)\b", _I),
    ],
    "offplatform_contact": [
        re.compile(r"\b(?:contact|message|text|reach|write|send|apply|dm|add|ping|call|chat with|submit)\b[^.\n]{0,50}?"
                   r"\b(?:on|via|through|at|by|over|using|to)\s+(?:our\s+|my\s+|the\s+)?(?:telegram|whats ?app|signal|"
                   r"wechat|viber)\b", _I),
        re.compile(r"\b(?:telegram|whats ?app|viber|signal)\s*(?::|at|number|no\.?|n[uú]mero|#|al|ao)?\s*"
                   r"(?:@[a-z0-9_]{4,}|\+?\d[\d\s\-().]{7,}\d)", _I),
        re.compile(r"\b(?:escr[ií]b(?:enos|eme|anos|ir|e)|cont[aá]ct(?:anos|ame|ar|a)|comun[ií]ca(?:te)?|"
                   r"env[ií](?:a|anos|ar|e|ame)|m[aá]nda(?:nos|me|r)?|ll[aá]ma(?:nos|me)|post[uú]la(?:te)?|"
                   r"escr[ií]banos|h[aá]blanos)\b[^.\n]{0,50}?\b(?:por|al|v[ií]a|a trav[eé]s de|en|a)\s+"
                   r"(?:el\s+|nuestro\s+)?(?:telegram|whats ?app|wsp|wpp|wasap)\b", _I),
        re.compile(r"\b(?:chama|chame|entre em contato|contate|envie|mande|manda|fale|candidate-se|"
                   r"me chama)\b[^.\n]{0,50}?\b(?:no|pelo|via|por|pelo nosso)\s+(?:telegram|whats ?app|zap|wpp)\b", _I),
        re.compile(r"(?:\bt\.me/|\btelegram\.me/|\bwa\.me/|chat\.whatsapp\.com/|api\.whatsapp\.com/send)", _I),
    ],
    "mlm_pattern": [
        re.compile(r"\bbe your own boss\b", _I),
        re.compile(r"\bunlimited (?:income|earnings)\b", _I),
        re.compile(r"\b(?:work|working) (?:from|at) home\b[^.\n]{0,50}\bno experience (?:needed|required|necessary)\b", _I),
        re.compile(r"\bno experience (?:needed|required|necessary)\b[^.\n]{0,50}\b(?:work|working) (?:from|at) home\b", _I),
        re.compile(r"\bearn (?:up to )?[$€£]\s?\d[\d,.]*\s*(?:per|a|/|every)\s*(?:day|week)\b[^.\n]{0,60}"
                   r"\b(?:home|part[- ]time|no experience)\b", _I),
        re.compile(r"\bs[eé] tu propio jefe\b", _I),
        re.compile(r"\b(?:ingresos|ganancias) ilimitad[oa]s\b", _I),
        re.compile(r"\btrabaja (?:desde|en) (?:tu )?casa\b[^.\n]{0,50}\bsin experiencia\b", _I),
        re.compile(r"\bsin experiencia\b[^.\n]{0,50}\btrabaja (?:desde|en) (?:tu )?casa\b", _I),
        re.compile(r"\bseja (?:o )?(?:seu|sua) pr[oó]pri[oa] chef[ea]\b", _I),
        re.compile(r"\b(?:renda|ganhos) ilimitad[oa]s?\b", _I),
        re.compile(r"\btrabalhe (?:de|em) casa\b[^.\n]{0,50}\bsem experi[eê]ncia\b", _I),
    ],
}
# cheap keyword prefilter per code (on lowercased text), so most jobs skip the regexes
_PRE = {
    "fee_to_apply": ("fee", "inscrip", "inscri", "registro", "cadastro", "pagar", "abonar", "taxa"),
    "starter_kit": ("kit", "vendor", "paquete"),
    "giftcard_payment": ("gift", "itunes", "google play", "steam card", "regalo", "presente"),
    "check_cashing": ("check", "cheque"),
    "reshipping": ("package", "parcel", "shipment", "merchandise", "paquete", "encomienda", "envío", "envio",
                   "pacote", "encomenda", "mercadoria"),
    "crypto_payment": ("bitcoin", "btc", "usdt", "tether", "crypto", "cripto", "ethereum"),
    "offplatform_contact": ("telegram", "whatsapp", "whats app", "signal", "wechat", "viber", "wsp", "wpp",
                            "wasap", "zap", "t.me/", "wa.me/"),
    "mlm_pattern": ("boss", "jefe", "chefe", "chefa", "unlimited", "ilimitad", "experience", "experiencia",
                    "experiência", "experiencia", "earn"),
}
# codes whose match must not sit in a warning sentence; fee also not in a benefits sentence
_GUARD_WARNING = {"fee_to_apply", "starter_kit", "giftcard_payment", "check_cashing", "reshipping",
                  "crypto_payment", "offplatform_contact", "personal_email_contact"}
_GUARD_BENEFIT = {"fee_to_apply", "starter_kit"}
_GIFT_CUSTOMER = re.compile(r"\b(customers?|guests?|clients?|shoppers?|clientes?|members?|patrons?)\b", _I)

_EMAIL = re.compile(r"[a-z0-9._%+-]+@([a-z0-9-]+(?:\.[a-z0-9-]+)+)", _I)
_URL = re.compile(r"\bhttps?://[^\s<>\"')\]]+", _I)
_THIRD_PARTY = re.compile(r"\b(candidates|customers|users|clients|clientes|leads|patients|drivers|"
                          r"members|merchants|friends|their)\b", _I)
_SENT_END = re.compile(r"[.!?\n]")


def _sentence(text, a, b):
    s = a
    while s > 0 and text[s - 1] not in ".!?\n" and a - s < 300:
        s -= 1
    m = _SENT_END.search(text, b)
    e = m.start() if m and m.start() - b < 300 else min(len(text), b + 300)
    return text[s:e]


def _snippet(text, a, b, width=150):
    pad = max(0, (width - (b - a)) // 2)
    s, e = max(0, a - pad), min(len(text), b + pad)
    return re.sub(r"\s+", " ", text[s:e]).strip()[:width]


_FRAUD_NOTICE = re.compile(r"\b(scams?|fraud\w*|phishing|beware|impersonat\w*|estafa\w*|fraude\w*|golpes?|"
                           r"suspicious|sospechos\w+|fake|falsos?|falsas?)\b", re.I)


def _in_fraud_notice(text, a, span=400):
    """True when the match sits inside an anti-fraud notice (often a bullet list of fake addresses)."""
    return bool(_FRAUD_NOTICE.search(text[max(0, a - span):a]))


def _near(text, a, b, rx, span=150):
    return bool(rx.search(text[max(0, a - span):b + span]))


def _match_code(code, text):
    """First match of code that survives its guards, as (start, end) or None."""
    for rx in _RX[code]:
        for m in rx.finditer(text):
            a, b = m.span()
            sent = _sentence(text, a, b)
            pre = sent[:max(0, sent.find(m.group(0)))] if m.group(0) in sent else sent
            if code in _GUARD_WARNING and _WARNING.search(pre[-120:]):
                continue
            if code in _GUARD_WARNING and re.search(r"\b(scam|fraud|phishing|estafa|fraude|golpe|beware|"
                                                    r"impersonat\w*)", sent, _I):
                continue
            if code in _GUARD_WARNING and _in_fraud_notice(text, a):
                continue
            if code in _GUARD_BENEFIT and _BENEFIT.search(sent):
                continue
            if code == "giftcard_payment" and (_GIFT_CUSTOMER.search(sent) or _PRODUCT.search(sent)):
                continue
            if code == "offplatform_contact":
                handle = re.search(r"(@[a-z0-9_]{4,}|\+?\d[\d\s\-().]{7,}\d|t\.me/|wa\.me/|whatsapp\.com/)",
                                   m.group(0), _I)
                if _PRODUCT.search(sent) and not handle:
                    continue
                if _THIRD_PARTY.search(m.group(0)):   # "reach candidates on WhatsApp": the company's product
                    continue
                if not _near(text, a, b, _CANDIDATE):  # community links (t.me/project) are not a contact
                    continue
            return a, b
    return None


def scam_signals(title, description, url=None, apply_url=None, slug=None, company_name=None, website=None):
    """List of {code, weight, snippet}. Pure function, no I/O."""
    text = (title or "") + "\n" + (description or "")
    low = text.lower()
    out = []

    def add(code, snippet):
        if all(r["code"] != code for r in out):
            out.append({"code": code, "weight": R.SCAM_WEIGHTS[code], "snippet": snippet[:150]})

    hosts = [h for h in {host_of(url), host_of(apply_url)} if h]
    desc_hosts = {host_of(u) for u in _URL.findall(description or "")} if "http" in low else set()
    for h in hosts + sorted(desc_hosts):
        bad = _suffix_match(h, R.BLOCKLIST_PORTALS)
        if bad:
            add("blocklisted_domain", f"{h}: {R.BLOCKLIST_PORTALS[bad][1]}")
    for h in hosts:
        if h in R.OFFPLATFORM_APPLY_HOSTS:
            add("offplatform_apply_link", f"apply link on {h}")
        elif h in R.SHORTENER_HOSTS:
            add("shortener_link", f"apply link through {h}")
    for h in hosts:
        if (h not in R.OFFPLATFORM_APPLY_HOSTS and h not in R.SHORTENER_HOSTS
                and not _suffix_match(h, R.ATS_HOSTS)
                and not company_owns_host(h, slug, company_name, website)):
            add("offsite_domain", f"url host {h} is not a known ATS nor the company's domain")
            break

    for code, keys in _PRE.items():
        if not any(k in low for k in keys):
            continue
        if code == "mlm_pattern":
            # one phrase alone is common in legit ads ("be your own boss" in physician practices,
            # "unlimited earnings" in commission sales); two distinct ones are the MLM pitch
            hits = [m for rx in _RX[code] for m in [rx.search(text)] if m]
            if len(hits) >= 2:
                add(code, _snippet(text, *hits[0].span()))
            continue
        hit = _match_code(code, text)
        if hit:
            add(code, _snippet(text, *hit))

    if "@" in text:
        for m in _EMAIL.finditer(text):
            dom = m.group(1).lower()
            if dom in R.PERSONAL_EMAIL_DOMAINS:
                a, b = m.span()
                sent = _sentence(text, a, b)
                if re.search(r"\b(scam|fraud|phishing|estafa|fraude|golpe|beware|never|nunca|jam[aá]s|"
                             r"impersonat\w*|n[aã]o)\b", sent, _I):
                    continue
                if _near(text, a, b, _CANDIDATE) and not _in_fraud_notice(text, a):
                    add("personal_email_contact", _snippet(text, a, b))
                    break
    return out


def scam_verdict(reasons):
    """(score, hidden). hidden only at high confidence."""
    score = min(100, sum(r["weight"] for r in reasons))
    codes = {r["code"] for r in reasons}
    strong = codes - {"offsite_domain", "shortener_link"}
    hidden = int(bool(codes & R.CRITICAL) or (score >= R.HIDE_SCORE and len(strong) >= 2))
    return score, hidden


# ============================================================================================
# Ghost signals

GHOST_OPEN_DAYS = 60
GHOST_POSTED_DAYS = 90
REPOST_WINDOW = 120
REPOST_MIN = 3
_EVERGREEN = re.compile(
    r"\b(talent (?:pool|community|network)|general application|open application|spontaneous application|"
    r"unsolicited application|future (?:opportunities|openings|roles)|expression of interest|"
    r"join our talent|initiativbewerbung|blindbewerbung|candidatura espont[aá]nea|candidature spontan[ée]e|"
    r"open sollicitatie|banco de talentos|bolsa de talento|banco de talento|spontanansökan)\b", _I)


def _day(iso_s):
    if not iso_s:
        return None
    try:
        d = _dt.datetime.fromisoformat(str(iso_s).replace("Z", "+00:00"))
    except ValueError:
        try:
            d = _dt.datetime.strptime(str(iso_s)[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return d.date().toordinal()


def norm_location(loc):
    s = (loc or "").lower()
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


def repost_key(company_name, title, location_raw):
    return f"{norm_company(company_name)}|{norm_title(title)}|{norm_location(location_raw)}"


def opened_day(posted_at, first_seen, posted_precision=None):
    days = [d for d in (_day(first_seen), _day(posted_at) if posted_precision != "unknown" else None) if d]
    return min(days) if days else None


def ghost_signals(title, posted_at, first_seen, today, posted_precision=None, repost_days=None):
    """List of {code, ...}. today = date ordinal. repost_days = sorted distinct opened days of other
    rows with the same repost_key (this job included). Pure function."""
    out = []
    od = opened_day(posted_at, first_seen, posted_precision)
    if od is not None and today - od > GHOST_OPEN_DAYS:
        out.append({"code": "open_60d", "days": today - od})
    pd = _day(posted_at) if posted_precision != "unknown" else None
    if pd is not None and today - pd > GHOST_POSTED_DAYS:
        out.append({"code": "posted_90d", "days": today - pd})
    if repost_days and od is not None:
        near = [d for d in repost_days if abs(d - od) <= REPOST_WINDOW]
        if len(near) >= REPOST_MIN:
            out.append({"code": "reposted", "times": len(near), "window_days": REPOST_WINDOW})
    if title and _EVERGREEN.search(title):
        out.append({"code": "evergreen_pool"})
    return out


GHOST_STRONG_OPEN_DAYS = 90


def is_ghost(reasons):
    """ghost=1 (the "posible oferta fantasma" label) only on strong evidence: open > 90 days, posted
    > 90 days ago, reposted, or an evergreen talent pool. Open 60 to 90 days stays a soft reason
    (open_60d) that the web shows as a hint, so the label keeps its meaning (60 d alone hit 47%)."""
    for r in reasons:
        if r["code"] in ("posted_90d", "reposted", "evergreen_pool"):
            return 1
        if r["code"] == "open_60d" and r.get("days", 0) > GHOST_STRONG_OPEN_DAYS:
            return 1
    return 0


def build_repost_index(con):
    """{repost_key: sorted distinct opened days} for keys with >= REPOST_MIN distinct days, over all
    rows (open and closed). Two passes over light columns keep memory low."""
    counts = {}
    sql = "SELECT company_name, title, location_raw, posted_at, first_seen, posted_precision FROM jobs"
    for cn, t, loc, pa, fs, pp in con.execute(sql):
        k = hash(repost_key(cn, t, loc))
        counts[k] = counts.get(k, 0) + 1
    multi = {k for k, n in counts.items() if n >= REPOST_MIN}
    counts = None
    days = {}
    for cn, t, loc, pa, fs, pp in con.execute(sql):
        key = repost_key(cn, t, loc)
        if hash(key) not in multi:
            continue
        d = opened_day(pa, fs, pp)
        if d is not None:
            days.setdefault(key, set()).add(d)
    return {k: sorted(v) for k, v in days.items() if len(v) >= REPOST_MIN}


# ============================================================================================
# Pass

def text_fp(title, description, url, apply_url):
    h = hashlib.sha1()
    for part in (title, description, url, apply_url):
        h.update((part or "").encode("utf-8", "replace"))
        h.update(b"\x00")
    return h.hexdigest()


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path):
    con = sqlite3.connect(path, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA cache_size=-8000")
    con.executescript(SCHEMA)
    con.commit()
    return con


def _write(con, fn, tries=30):
    """Run fn(con) in one short transaction; retry while a crawl holds the write lock."""
    for i in range(tries):
        try:
            with con:
                return fn(con)
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) and "busy" not in str(e) or i == tries - 1:
                raise
            time.sleep(min(30, 2 + i * 2))


def _meta(con, key, value=None):
    if value is None:
        r = con.execute("SELECT value FROM quality_meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None
    con.execute("INSERT INTO quality_meta (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET "
                "value=excluded.value", (key, value))


GHOST_EVERY_S = 6 * 3600  # ghost labels change by days; a full walk every 6 h is plenty


def run(con, mode="incremental", since=None, log=print, today=None, deadline=None):
    """mode: 'all' | 'incremental' | 'since'. deadline: time.time() value after which the text rules stop
    starting batches (stats complete=False; the incremental cursor does not move). Returns stats dict."""
    started = now_iso()
    today = today or _dt.datetime.now(_dt.timezone.utc).date().toordinal()
    if mode == "incremental":
        since = _meta(con, "last_run_started")
        if since is None:
            mode = "all"
    websites = {(a, s): w for a, s, w in con.execute(
        "SELECT ats, slug, website FROM companies WHERE website IS NOT NULL AND website != ''")}
    stats = {"mode": mode, "since": since, "text_checked": 0, "text_skipped_unchanged": 0,
             "ghost_updated": 0, "open_jobs": 0, "complete": True}

    # 1) text rules: language + scam, for new / changed jobs. A run cut short by the deadline saves its
    # position (text_cursor = cycle start | since | last id) and the next run with the same since resumes
    # there, so a large walk finishes over several runs instead of restarting forever. The cycle's start
    # becomes last_run_started when the walk completes, so nothing that changed meanwhile is missed.
    last = ""
    cur = (_meta(con, "text_cursor") or "").split("|")
    if len(cur) == 3 and cur[1] == str(since):
        started, last = cur[0], cur[2]
        stats["resumed_from"] = last
    while True:
        if deadline and time.time() > deadline:
            stats["complete"] = False
            break
        if mode == "all":
            rows = con.execute(
                "SELECT j.id, j.source, j.company_slug, j.company_name, j.title, j.description_text, j.url, "
                "j.apply_url, q.text_fp FROM jobs j LEFT JOIN job_quality q ON q.job_id = j.id "
                "WHERE j.is_open=1 AND j.id > ? ORDER BY j.id LIMIT ?", (last, BATCH)).fetchall()
        else:
            rows = con.execute(
                "SELECT j.id, j.source, j.company_slug, j.company_name, j.title, j.description_text, j.url, "
                "j.apply_url, q.text_fp FROM jobs j LEFT JOIN job_quality q ON q.job_id = j.id "
                "WHERE j.is_open=1 AND j.id > ? AND (q.job_id IS NULL OR j.last_seen >= ? OR "
                "j.first_seen >= ?) ORDER BY j.id LIMIT ?", (last, since, since, BATCH)).fetchall()
        if not rows:
            break
        last = rows[-1][0]
        out = []
        ts = now_iso()
        for jid, src, slug, cname, title, desc, url, aurl, old_fp in rows:
            fp = text_fp(title, desc, url, aurl)
            if mode != "all" and fp == old_fp:
                stats["text_skipped_unchanged"] += 1
                continue
            lang = detect_lang(title, desc)
            reasons = scam_signals(title, desc, url, aurl, slug, cname, websites.get((src, slug)))
            score, hidden = scam_verdict(reasons)
            out.append((jid, lang, score, json.dumps(reasons, ensure_ascii=False), hidden, ts, fp))
        if out:
            _write(con, lambda c: c.executemany(
                "INSERT INTO job_quality (job_id, lang, scam_score, scam_reasons, hidden, checked_at, text_fp) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET lang=excluded.lang, "
                "scam_score=excluded.scam_score, scam_reasons=excluded.scam_reasons, "
                "hidden=excluded.hidden, checked_at=excluded.checked_at, text_fp=excluded.text_fp", out))
            stats["text_checked"] += len(out)
        _write(con, lambda c, cur=f"{started}|{since}|{last}": _meta(c, "text_cursor", cur))
        if stats["text_checked"] and stats["text_checked"] % 20000 < len(out):
            log(f"  text: {stats['text_checked']} checked")

    # 2) ghost labels: time-dependent, recomputed for every open job (no description read). A full walk,
    # so it runs when time is left or when the last one is older than GHOST_EVERY_S (labels move by days).
    ghost_at = _meta(con, "ghost_at")
    stale = ghost_at is None or time.time() - float(ghost_at) > GHOST_EVERY_S
    run_ghost = stale or not (deadline and time.time() > deadline)
    stats["ghost_ran"] = run_ghost
    reposts = build_repost_index(con) if run_ghost else {}
    stats["repost_keys"] = len(reposts)
    last = ""
    while run_ghost:
        rows = con.execute(
            "SELECT j.id, j.company_name, j.title, j.location_raw, j.posted_at, j.first_seen, j.posted_precision, "
            "q.ghost, q.ghost_reasons FROM jobs j JOIN job_quality q ON q.job_id = j.id "
            "WHERE j.is_open=1 AND j.id > ? ORDER BY j.id LIMIT ?", (last, BATCH)).fetchall()
        if not rows:
            break
        last = rows[-1][0]
        stats["open_jobs"] += len(rows)
        upd = []
        for jid, cn, title, loc, pa, fs, pp, og, ogr in rows:
            reasons = ghost_signals(title, pa, fs, today, pp, reposts.get(repost_key(cn, title, loc)))
            g, gr = is_ghost(reasons), json.dumps(reasons)
            if g != og or gr != ogr:
                upd.append((g, gr, jid))
        if upd:
            _write(con, lambda c: c.executemany(
                "UPDATE job_quality SET ghost=?, ghost_reasons=? WHERE job_id=?", upd))
            stats["ghost_updated"] += len(upd)

    # 3) rows whose job no longer exists
    def finish(c):
        stats["pruned"] = c.execute("DELETE FROM job_quality WHERE job_id NOT IN (SELECT id FROM jobs)").rowcount
        if stats["complete"]:
            _meta(c, "last_run_started", started)
            c.execute("DELETE FROM quality_meta WHERE key='text_cursor'")
        if run_ghost:
            _meta(c, "ghost_at", str(time.time()))
        _meta(c, "last_run_stats", json.dumps(stats))
    _write(con, finish)
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="data/jobs.db")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--all", action="store_true", help="re-check every open job")
    g.add_argument("--since", help="ISO timestamp: jobs seen or first seen since then")
    a = ap.parse_args(argv)
    con = connect(a.db)
    mode = "all" if a.all else ("since" if a.since else "incremental")
    stats = run(con, mode, a.since)
    print(json.dumps(stats, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
