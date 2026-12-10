"""radar web: public job search over the engine's SQLite DB (read-only). Standard library only.

Public:  /  (search; ?empresa=<source>:<slug> narrows it to one company)  /empresas?pais=&modalidad=&min=&q=
         (companies ranked by jobs that accept the country; same fragment update as /)  /sitemap.xml  /robots.txt
         /oferta?id=  /fuentes  /creditos  /modo?m=&volver=  /api/globo?pais=  /api/jobs  /api/stats  /static/*  /healthz
         /para-ti  (CV matching page: the CV is read in the browser, never sent; needs JavaScript)
         POST /api/para-ti  (the only POST: a small JSON profile of taxonomy ids, application/json, at most
         match.MAX_BODY bytes; answers the escaped results fragment. Validated strictly, rate-limited like
         /api/*, never logged or stored: the access log has the path only)
         The design is Atlas (render.py); a ?tema=... parameter from old links is ignored. /creditos lists the atlas paintings (always atlas layout).
         static/atlas/* (paintings, fonts, generated css) is read from disk per request; names that carry a
         content hash are cached for a year as immutable.
         /modo sets the colour-mode cookie (claro|oscuro; auto clears it) and 303s back to a local path.
         HTML depends on that cookie, so HTML responses are no-cache with an ETag (304 when unchanged)
         and carry Vary: Cookie.
         ?proto=1 turns on the two WebGL prototypes (opt-in, paused).
         / with the request header "X-Radar-Partial: 1" returns only the hero and the results (same escaped
         markup, minimal document) for the in-place filter update in static/app.*.js; / always answers
         with Vary: Cookie, X-Radar-Partial so no cache mixes the two.
         /ir?id=<job id> | /ir?portal=<name>&q=&pais=  (302 to the job's own page or to the portal search,
         rebuilt here from the database or portals.py: never an arbitrary URL; counts the click)
Usage:   anonymous per-day counters (usage.py): page views, unique visitors (daily-salted hash, never stored),
         search terms, /para-ti queries, clicks out, where visitors came from. No IP, cookie or profile is kept.
Owner:   /panel  /api/panel   (HTTP Basic auth; 404 unless RADAR_USER and RADAR_PASS_HASH are set)

Environment:
  RADAR_DB          path to jobs.db (default ../engine/data/jobs.db)
  RADAR_HOST        bind address (default 127.0.0.1; the Cloudflare tunnel connects locally)
  RADAR_PORT        default 8080
  RADAR_USER        owner user name for /panel
  RADAR_PASS_HASH   "pbkdf2_sha256:<iterations>:<salt_hex>:<hash_hex>" (only format accepted; generate with: python server.py hash)
  RADAR_RATE        requests per minute per IP for search, /empresas and /api/* (default 60)
  RADAR_SITE        public origin for canonical, Open Graph and sitemap URLs (default https://jobs.chaskilabs.com)
  RADAR_SKILLS      skills taxonomy directory for /para-ti (default ../engine/skills)
  RADAR_USAGE_DB    SQLite file for the usage counters (unset: kept in memory only)

Make a hash:  python server.py hash     (asks for the password, prints the value for RADAR_PASS_HASH)
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import geo_es  # noqa: E402
import globo as G  # noqa: E402
import jobindex as J  # noqa: E402
import match as M  # noqa: E402
import queries as Q  # noqa: E402
import portals as P  # noqa: E402
import render as R  # noqa: E402
import usage as U  # noqa: E402

DEFAULT_DB = os.path.normpath(os.path.join(HERE, "..", "engine", "data", "jobs.db"))
MAX_TARGET = 2048          # longest accepted path + query string
MAX_CONCURRENT = 16        # requests handled at once; the rest get 503
PANEL_TTL = 15 * 60          # owner panel catalogue numbers are recomputed at most this often
STATIC_TYPES = {".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".woff2": "font/woff2",
                ".avif": "image/avif", ".webp": "image/webp", ".jpg": "image/jpeg", ".png": "image/png",
                ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
                ".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8"}  # own static dirs only
HASHED = re.compile(r"\.[0-9a-f]{10}\.[a-z0-9]+$")  # name.<10 hex content hash>.ext
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_STATIC = "public, max-age=86400"

# script-src 'self': only our own files (theme switch, in-place filters, opt-in prototypes); never inline.
# connect-src 'self': the in-place filter update fetches the search page fragments from this same origin.
CSP = ("default-src 'none'; style-src 'self'; img-src 'self'; font-src 'self'; script-src 'self'; "
       "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
CSP_PROTO = CSP  # ?proto=1 pages need nothing more now (same-origin fetch is allowed everywhere)
# /para-ti only: pdf.js parses a dropped PDF in a worker served from this origin (isEvalSupported is off)
CSP_PARATI = CSP + "; worker-src 'self'"
# With OCR installed (static/ocr/, render.OCR_DIR): Tesseract is WebAssembly, and compiling WebAssembly needs
# 'wasm-unsafe-eval' (it allows WebAssembly.compile/instantiate only; eval and new Function stay blocked). The wasm
# runs in a dedicated worker, and a worker follows the CSP of its own script response, so the OCR scripts get it
# too. Nothing else changes: scripts, workers, wasm bytes and language data all come from this origin.
CSP_WASM = CSP.replace("script-src 'self'", "script-src 'self' 'wasm-unsafe-eval'")
CSP_PARATI_OCR = CSP_WASM + "; worker-src 'self'"
OCR_TYPES = {".js": STATIC_TYPES[".js"], ".gz": "application/gzip", ".md": "text/plain; charset=utf-8",
             ".txt": STATIC_TYPES[".txt"]}  # static/ocr only (fixed vendor names, see static/ocr/README.md)
MATCH_PATH = "/api/para-ti"
PARTIAL_HEADER = "X-Radar-Partial"
VARY_SEARCH = "Cookie, X-Radar-Partial"
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), interest-cohort=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


# ---------------------------------------------------------------- colour mode cookie and safe redirects

MODE_COOKIE = "modo"
MODE_VALUES = ("claro", "oscuro")  # "auto" = no cookie
MAX_RETURN = 500
# characters kept as-is in the Location header; everything else (non-ASCII, spaces, quotes) is %-encoded
LOCATION_SAFE = "/?&=%:+,;@-._~!$'()*[]"


def read_mode(cookie_header):
    """The modo cookie value if it is exactly claro or oscuro, else "" (auto). Never trusts other values."""
    for part in (cookie_header or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name == MODE_COOKIE and value in MODE_VALUES:
            return value
    return ""


def safe_return(value):
    """A local path to send the visitor back to, or "/". Blocks open redirects and header injection:
    must start with one "/", no "//" or "/\\" (also %-encoded), no backslash, no control characters
    (CR/LF), no scheme or host, at most MAX_RETURN characters."""
    if not isinstance(value, str) or not value or len(value) > MAX_RETURN:
        return "/"
    if any(ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value:
        return "/"
    if not value.startswith("/") or value.startswith("//") or value[1:4].lower() in ("%2f", "%5c"):
        return "/"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return "/"
    return value


def location(path):
    """Header-safe (ASCII only, no CR/LF possible) form of an already validated local path."""
    return quote(path, safe=LOCATION_SAFE)


def is_https(handler):
    """True when the visitor used HTTPS. Behind the local Cloudflare tunnel the proxy headers are trusted
    only from loopback peers, exactly like CF-Connecting-IP."""
    try:
        loopback = ipaddress.ip_address(handler.client_address[0]).is_loopback
    except ValueError:
        return False
    if not loopback:
        return False
    if (handler.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https":
        return True
    return '"scheme":"https"' in (handler.headers.get("CF-Visitor") or "").replace(" ", "").lower()


# ---------------------------------------------------------------- password hashes

def make_hash(password, iterations=600_000):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256:{iterations}:{salt.hex()}:{dk.hex()}"


def check_password(password, stored):
    """Constant-time check against 'pbkdf2_sha256:iter:salt:hash' (the only accepted format)."""
    if not stored or password is None:
        return False
    parts = stored.strip().split(":")
    try:
        if parts[0] == "pbkdf2_sha256" and len(parts) == 4:
            it, salt, want = int(parts[1]), bytes.fromhex(parts[2]), bytes.fromhex(parts[3])
            if not 1_000 <= it <= 10_000_000:
                return False
            got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, it)
            return hmac.compare_digest(got, want)
    except ValueError:
        return False
    return False


class Auth:
    def __init__(self, user, pass_hash):
        self.user = user or ""
        self.pass_hash = pass_hash or ""

    @property
    def enabled(self):
        return bool(self.user and self.pass_hash)

    def ok(self, header):
        if not self.enabled or not header or not header.startswith("Basic "):
            return False
        try:
            raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
        user, sep, pw = raw.partition(":")
        if not sep:
            return False
        user_ok = hmac.compare_digest(user.encode("utf-8"), self.user.encode("utf-8"))
        pw_ok = check_password(pw, self.pass_hash)
        return user_ok and pw_ok


# ---------------------------------------------------------------- rate limiting

class RateLimiter:
    """Fixed one-minute windows per key. Bounded memory."""

    def __init__(self, per_minute, max_keys=20_000):
        self.per_minute = per_minute
        self.max_keys = max_keys
        self.lock = threading.Lock()
        self.buckets = {}

    def allow(self, key, now=None):
        now = now if now is not None else time.monotonic()
        window = int(now // 60)
        with self.lock:
            w, n = self.buckets.get(key, (window, 0))
            if w != window:
                w, n = window, 0
            n += 1
            if len(self.buckets) >= self.max_keys and key not in self.buckets:
                self.buckets = {k: v for k, v in self.buckets.items() if v[0] == window}
                if len(self.buckets) >= self.max_keys:
                    return False
            self.buckets[key] = (w, n)
            return n <= self.per_minute

    def refund(self, key, now=None):
        """Give back one slot (used after a successful login that had reserved one)."""
        now = now if now is not None else time.monotonic()
        with self.lock:
            w, n = self.buckets.get(key, (None, 0))
            if w == int(now // 60) and n > 0:
                self.buckets[key] = (w, n - 1)

    def blocked(self, key, now=None):
        """Peek without counting: is this key already over its budget in the current window?"""
        now = now if now is not None else time.monotonic()
        with self.lock:
            w, n = self.buckets.get(key, (None, 0))
            return w == int(now // 60) and n >= self.per_minute


# ---------------------------------------------------------------- app

class App:
    def __init__(self, db_path, auth, rate_per_minute=60, skills_dir=None, usage_db=None):
        self.db_path = db_path
        self.usage = U.Usage(usage_db)
        self.taxo = M.load_taxo(skills_dir or M.SKILLS_DIR)  # None: /para-ti answers 503, the rest works
        self.auth = auth
        self.rate = RateLimiter(rate_per_minute)
        self.auth_fail = RateLimiter(10)  # failed logins per IP per minute
        self.slots = threading.BoundedSemaphore(MAX_CONCURRENT)
        self.panel_async = False          # main() turns it on: owner stats in the background (see owner_stats)
        self.panel_lock = threading.Lock()
        self.panel_cache = (None, 0.0)
        self.panel_busy = False
        self.index = J.JobIndex(db_path, taxo=self.taxo)  # in-memory index, rebuilt in the background (jobindex.py)
        self.static = {}
        sdir = os.path.join(HERE, "static")
        for name in os.listdir(sdir):
            ext = os.path.splitext(name)[1]
            if ext in STATIC_TYPES and os.path.isfile(os.path.join(sdir, name)):
                with open(os.path.join(sdir, name), "rb") as fh:
                    self.static["/static/" + name] = (STATIC_TYPES[ext], fh.read())
        # Paintings are large (about 100 MB in all): index them once (exact names only, no path joins on
        # request input) and read the one asked for from disk.
        self.files = {}
        for sub in ("atlas", "proto", "pdfjs"):
            adir = os.path.join(sdir, sub)
            if not os.path.isdir(adir):
                continue
            for name in os.listdir(adir):
                ext = os.path.splitext(name)[1]
                full = os.path.join(adir, name)
                if ext in STATIC_TYPES and ext != ".json" and os.path.isfile(full):  # build manifests stay private
                    self.files[f"/static/{sub}/" + name] = (STATIC_TYPES[ext], full)
        odir = os.path.join(sdir, "ocr")
        if R.OCR_DIR and os.path.isdir(odir):   # served only when complete (README.md stays private)
            for name in os.listdir(odir):
                ext = os.path.splitext(name)[1]
                full = os.path.join(odir, name)
                if ext in OCR_TYPES and name != "README.md" and os.path.isfile(full):
                    self.files["/static/ocr/" + name] = (OCR_TYPES[ext], full)

    def search(self, con, f, per_page=Q.PER_PAGE):
        """The in-memory index once it is built (fast), the SQL path until then (same results)."""
        if self.index.ready:
            return self.index.search(con, f, per_page)
        return Q.search(con, f, per_page=per_page)

    def companies(self, con, f):
        """Ranked company rows for a parse_company_filters dict: the index once built, the SQL path until then."""
        cf = Q.company_query(f)
        if self.index.ready:
            return self.index.companies(cf)
        return Q.companies(con, cf)

    def company_details(self, con, f, rows):
        """Top titles, last seen and workplace for the rows on the page (the SQL rows already have them)."""
        if self.index.ready and any("top" not in r for r in rows):
            self.index.company_details(Q.company_query(f), rows)
        return rows

    def countries(self, con):
        if self.index.ready:
            return self.index.countries_with_jobs()
        return Q.countries_with_jobs(con)

    def stats(self, con):
        return self.index.stats(con) if self.index.ready else Q.public_stats(con)

    def owner_stats(self, con):
        """The owner panel's catalogue numbers. Q.owner_stats scans every job (minutes on the small production
        box), so with panel_async it runs in a background thread and the panel shows the last result: (stats or
        None while the first one is being computed, unix time it was computed). Never more than one at a time."""
        if not self.panel_async:
            return Q.owner_stats(con), time.time()
        with self.panel_lock:
            stats, at = self.panel_cache
            stale = stats is None or time.time() - at > PANEL_TTL
            if stale and not self.panel_busy:
                self.panel_busy = True
                threading.Thread(target=self._compute_panel, name="panel-stats", daemon=True).start()
        return stats, at

    def _compute_panel(self):
        try:
            con = Q.connect_ro(self.db_path)
            try:
                stats = Q.owner_stats(con)
            finally:
                con.close()
            with self.panel_lock:
                self.panel_cache = (stats, time.time())
        except Exception as ex:  # keep the last good numbers; log the type only
            print(f"panel stats failed: {type(ex).__name__}", flush=True)
        finally:
            with self.panel_lock:
                self.panel_busy = False

    def con(self):
        """A fresh read-only connection per request (cheap for SQLite, nothing left open)."""
        return Q.connect_ro(self.db_path)


def client_ip(handler):
    """Peer address; behind the local Cloudflare tunnel, trust CF-Connecting-IP only from loopback."""
    peer = handler.client_address[0]
    try:
        loopback = ipaddress.ip_address(peer).is_loopback
    except ValueError:
        loopback = False
    if loopback:
        cf = (handler.headers.get("CF-Connecting-IP") or "").strip()
        try:
            return str(ipaddress.ip_address(cf))
        except ValueError:
            pass
    return peer


class Handler(BaseHTTPRequestHandler):
    server_version = "radar"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 15
    app = None  # set by make_server

    # -- plumbing

    def send(self, code, body, ctype="text/html; charset=utf-8", cache="no-store", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        if ctype.startswith("text/html"):
            # The HTML depends on the colour-mode cookie. no-cache makes the browser revalidate every time
            # (a 303 back to the same page after /modo must show the new mode); the ETag keeps that cheap.
            cache = "no-cache" if cache != "no-store" and not cache.startswith("private, no-store") else cache
            extra = {"Vary": "Cookie", **(extra or {})}
            if code == 200:
                tag = '"' + hashlib.sha256(body).hexdigest()[:24] + '"'
                extra["ETag"] = tag
                if tag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
                    code, body = 304, b""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in SECURITY_HEADERS.items():
            if k == "Content-Security-Policy" and getattr(self, "proto", False):
                v = CSP_PROTO
            if k == "Content-Security-Policy" and getattr(self, "csp", None):
                v = self.csp
            self.send_header(k, v)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, code, obj, cache="no-store"):
        data = json.dumps(obj, ensure_ascii=True, separators=(",", ":"))
        data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        self.send(code, data, "application/json; charset=utf-8", cache)

    def fail(self, code, msg, api=False):
        if api:
            self.send_json(code, {"error": msg})
        else:
            self.send(code, R.error_page(str(code), msg))

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S"), fmt % args))

    # -- anonymous usage counts (usage.py): GET/POST from browsers only

    def human(self):
        return self.command != "HEAD" and not U.is_bot(self.headers.get("User-Agent") or "")

    def count(self, kind, key=""):
        if self.human():
            self.app.usage.hit(kind, key)

    def page_view(self, path, qs, ip):
        """A full page: the view, the visitor (hashed for today only) and where it came from."""
        if not self.human():
            return
        u = self.app.usage
        u.hit("vista", path)
        u.visitor(ip, self.headers.get("User-Agent") or "")
        src = (qs.get("utm_source") or [""])[0]
        if not src:
            ref = urlsplit(self.headers.get("Referer") or "").hostname or ""
            own = urlsplit(R.SITE).hostname or ""
            src = "" if not ref or ref == own or ref.endswith("." + own) else ref.removeprefix("www.")
        if src:
            u.hit("origen", src)

    def log_request(self, code="-", size="-"):
        path = urlsplit(self.path).path[:120]
        self.log_message('"%s %s" %s', self.command, path, code)

    # -- methods

    def do_GET(self):
        self.handle_safe()

    def do_HEAD(self):
        self.handle_safe()

    def _method_not_allowed(self):
        self.close_connection = True
        self.send(405, "Método no permitido", "text/plain; charset=utf-8", extra={"Allow": "GET, HEAD"})

    def do_POST(self):
        if urlsplit(self.path).path != MATCH_PATH:
            return self._method_not_allowed()
        self.handle_safe()

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _method_not_allowed

    def handle_safe(self):
        app = self.app
        if not app.slots.acquire(timeout=2):
            self.close_connection = True
            return self.send(503, "Ocupado, prueba en unos segundos", "text/plain; charset=utf-8",
                             extra={"Retry-After": "5"})
        try:
            self.route()
        except sqlite3.Error:
            self.log_message("db error on %s", urlsplit(self.path).path[:120])
            self.fail(503, "La base de datos no está disponible ahora.")
        except Exception as ex:  # never leak a traceback to the client
            self.log_message("error %s on %s", type(ex).__name__, urlsplit(self.path).path[:120])
            self.fail(500, "Error interno.")
        finally:
            app.slots.release()

    def route(self):
        app = self.app
        self.csp = None  # a per-page CSP (only /para-ti) never leaks to the next request on a kept-alive connection
        if len(self.path) > MAX_TARGET:
            self.close_connection = True
            return self.fail(414, "La dirección es demasiado larga.")
        try:
            clen = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            clen = -1
        parts = urlsplit(self.path)
        path = parts.path
        body = b""
        if self.command == "POST":  # only MATCH_PATH gets here (do_POST)
            if self.headers.get("Transfer-Encoding") or not 0 < clen <= M.MAX_BODY:
                self.close_connection = True
                return self.send(413, "Perfil demasiado grande.", "text/plain; charset=utf-8")
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self.close_connection = True
                return self.send(415, "Se espera application/json.", "text/plain; charset=utf-8")
            body = self.rfile.read(clen)
        elif clen != 0 or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self.fail(413, "Este sitio no acepta cuerpos en las peticiones.")
        elif path == MATCH_PATH:
            self.close_connection = True
            return self.send(405, "Método no permitido", "text/plain; charset=utf-8", extra={"Allow": "POST"})
        try:
            qs = parse_qs(parts.query, max_num_fields=20, strict_parsing=False)
        except ValueError:
            return self.fail(400, "Parámetros inválidos.")
        ip = client_ip(self)
        self.proto = (qs.get("proto") or [""])[0] == "1"
        R.set_context(read_mode(self.headers.get("Cookie")), safe_return(self.path), self.proto)

        if path in app.static:
            ctype, data = app.static[path]
            return self.send(200, data, ctype, cache=CACHE_IMMUTABLE if HASHED.search(path) else CACHE_STATIC)
        if path in app.files:
            ctype, full = app.files[path]
            with open(full, "rb") as fh:
                data = fh.read()
            if path.startswith("/static/ocr/") and path.endswith(".js"):
                self.csp = CSP_WASM   # the OCR worker's own policy (see CSP_WASM)
            return self.send(200, data, ctype, cache=CACHE_IMMUTABLE if HASHED.search(path) else CACHE_STATIC)
        if path == "/modo":
            return self.set_mode(qs)
        if path == "/healthz":
            return self.send(200, "ok", "text/plain; charset=utf-8")
        if path == "/robots.txt":
            return self.send(200, R.robots_txt(), "text/plain; charset=utf-8", cache="public, max-age=3600")

        limited = path in ("/", "/empresas") or path.startswith("/api/")
        if limited and not app.rate.allow(ip):
            self.close_connection = True
            msg = "Demasiadas consultas. Espera un minuto."
            if path.startswith("/api/"):
                return self.send_json(429, {"error": msg})
            return self.send(429, R.error_page("429", msg), extra={"Retry-After": "60"})

        con = app.con()
        try:
            if path == MATCH_PATH:
                return self.para_ti(body, con)
            return self.dispatch(path, qs, con, ip)
        finally:
            con.close()

    def dispatch(self, path, qs, con, ip):
        app = self.app
        if path == "/":
            f = Q.parse_filters(qs)
            total, jobs = app.search(con, f)
            if f.get("q") and f.get("pagina", 1) == 1:
                self.count("busqueda", f["q"])
            if self.headers.get(PARTIAL_HEADER) != "1":
                self.page_view(path, qs, ip)
            if self.proto and f.get("pais") in geo_es.COUNTRIES:
                R.CTX.globe = G.summary(con, f["pais"])
            vary = {"Vary": VARY_SEARCH}
            if self.headers.get(PARTIAL_HEADER) == "1" and not self.proto:
                return self.send(200, R.search_partial(f, total, jobs, app.stats(con)), cache="no-cache", extra=vary)
            return self.send(200, R.search_page(f, total, jobs, app.stats(con)), cache="public, max-age=60",
                             extra=vary)
        if path == "/empresas":
            f = Q.parse_company_filters(qs)
            if self.headers.get(PARTIAL_HEADER) != "1":
                self.page_view(path, qs, ip)
            rows = app.companies(con, f)
            least = int(f.get("min", 1))
            if least > 1:
                rows = [r for r in rows if r["n"] >= least]
            first = (f["pagina"] - 1) * Q.CO_PER_PAGE
            page = rows[first:first + Q.CO_PER_PAGE]
            app.company_details(con, f, page)
            titles = Q.titles_by_ids(con, [j for r in page for j in r["top"]])
            stats = app.stats(con)
            vary = {"Vary": VARY_SEARCH}
            if self.headers.get(PARTIAL_HEADER) == "1":
                return self.send(200, R.company_partial(f, len(rows), page, titles, stats), cache="no-cache",
                                 extra=vary)
            return self.send(200, R.company_page(f, len(rows), page, titles, stats), cache="public, max-age=60",
                             extra=vary)
        if path == "/sitemap.xml":
            return self.send(200, R.sitemap_xml(app.countries(con), app.stats(con).get("last_crawl")),
                             "application/xml; charset=utf-8", cache="public, max-age=3600")
        if path == "/oferta":
            job = Q.get_job(con, (qs.get("id") or [""])[0])
            if not job:
                return self.fail(404, "No encontramos esa oferta.")
            self.page_view(path, qs, ip)
            pais = Q.parse_filters({"pais": qs.get("pais") or [""]}).get("pais", "")
            return self.send(200, R.detail_page(job, None, pais=pais),
                             cache="public, max-age=300")
        if path == "/para-ti":
            self.csp = CSP_PARATI_OCR if R.OCR_DIR else CSP_PARATI
            self.page_view(path, qs, ip)
            return self.send(200, R.parati_page(app.taxo), cache="public, max-age=300")
        if path in ("/creditos", "/fuentes"):
            self.page_view(path, qs, ip)
        if path == "/ir":
            return self.go_out(qs, con)
        if path == "/postular":  # fake door: count the interest, nothing about the person
            job_id = (qs.get("id") or [""])[0]
            job = Q.get_job(con, job_id) if job_id else None
            self.count("postular")
            return self.send(200, R.postular_page(job["id"] if job else ""), cache="no-store",
                             extra={"X-Robots-Tag": "noindex"})
        if path == "/creditos":
            return self.send(200, R.credits_page(), cache="public, max-age=3600")
        if path == "/fuentes":
            return self.send(200, R.sources_page(), cache="public, max-age=3600")
        if path == "/api/jobs":
            f = Q.parse_filters(qs)
            per = Q._int((qs.get("por_pagina") or [""])[0], 1, Q.MAX_PER_PAGE, Q.PER_PAGE)
            total, jobs = app.search(con, f, per_page=per)
            out = {"total": total, "pagina": f["pagina"], "por_pagina": per,
                   "filtros": {k: v for k, v in f.items() if k != "pagina"},
                   "jobs": [Q.public_job(j) for j in jobs]}
            return self.send_json(200, out, cache="public, max-age=60")
        if path == "/api/globo":
            # numbers and ISO codes only: [{cc, lat, lng, n}], at most G.MAX_POINTS, cached in memory
            pais = (qs.get("pais") or [""])[0]
            if not (len(pais) == 2 and pais.isascii() and pais.isalpha() and pais.upper() in geo_es.COUNTRIES):
                return self.send_json(400, {"error": "pais debe ser un código de país de la lista (por ejemplo PE)."})
            return self.send_json(200, G.summary(con, pais.upper())["points"], cache="public, max-age=300")
        if path == "/api/stats":
            return self.send_json(200, app.stats(con), cache="public, max-age=60")
        if path in ("/panel", "/api/panel"):
            return self.owner(path, con, ip)
        return self.fail(404, "Esta página no existe.", api=path.startswith("/api/"))

    def go_out(self, qs, con):
        """/ir: count the click, then 302 to a URL rebuilt here (the job's own page from the database, or a
        portals.py search link). Never redirects to a URL taken from the request."""
        dest, kind, key = "", "", ""
        job_id = (qs.get("id") or [""])[0]
        portal = (qs.get("portal") or [""])[0]
        if job_id:
            job = Q.get_job(con, job_id)
            url = (job or {}).get("url") or ""
            if url.startswith(("https://", "http://")):
                dest, kind = url, "clic_oferta"
        elif portal:
            q, pais = (qs.get("q") or [""])[0], (qs.get("pais") or [""])[0] or None
            for name, url in P.links(q, pais) + P.referral_links(q):
                if name == portal:
                    dest, kind, key = url, "clic_portal", name
                    break
        if not dest:
            return self.fail(404, "Este enlace no existe.")
        self.count(kind, key)
        return self.send(302, "", "text/plain; charset=utf-8", cache="no-store",
                         extra={"Location": quote(dest, safe=LOCATION_SAFE + "#"), "X-Robots-Tag": "noindex"})

    def para_ti(self, body, con):
        """POST /api/para-ti: the profile (ids only) -> the ranked results fragment. The body is parsed, used and
        dropped: never logged (log_request prints the path only; errors log the exception type only), never
        stored, never echoed back."""
        app = self.app
        nores = {"X-Robots-Tag": "noindex"}
        if app.taxo is None:
            return self.send(503, R.match_message("La búsqueda por CV no está disponible ahora."), cache="no-store",
                             extra=nores)
        try:
            prof = M.parse_profile(body, app.taxo)
        except ValueError:
            return self.send(400, R.match_message("No pudimos leer tu perfil. Recarga la página e inténtalo de nuevo."),
                             cache="no-store", extra=nores)
        snap = app.index.snap
        if snap is None or getattr(snap, "match", None) is None:
            return self.send(503, R.match_message("Estamos preparando las ofertas. Prueba en unos segundos."),
                             cache="no-store", extra={**nores, "Retry-After": "10"})
        if prof.pagina == 1:
            self.count("parati")   # that a query happened; nothing about the profile
        ok = J.JobIndex._ok_combos(snap, prof.pais)
        total, res = M.rank(snap, snap.match, prof, ok, limit=M.PER_PAGE * M.MAX_PAGES)
        first = (prof.pagina - 1) * M.PER_PAGE
        page = res[first:first + M.PER_PAGE]
        jobs = {j["id"]: j for j in Q.rows_by_ids(con, [r["id"] for r in page])}
        return self.send(200, R.match_partial(prof, total, len(res), page, jobs, app.taxo), cache="no-store",
                         extra=nores)

    def set_mode(self, qs):
        m = (qs.get("m") or [""])[0]
        back = location(safe_return((qs.get("volver") or ["/"])[0]))
        secure = "; Secure" if is_https(self) else ""
        if m in MODE_VALUES:
            # not HttpOnly on purpose: the theme script writes the same cookie (a theme preference only;
            # read_mode accepts nothing but claro/oscuro)
            cookie = f"{MODE_COOKIE}={m}; Path=/; Max-Age=31536000; SameSite=Lax{secure}"
        else:  # auto, or anything unexpected: forget the choice
            cookie = f"{MODE_COOKIE}=; Path=/; Max-Age=0; SameSite=Lax{secure}"
        return self.send(303, "", "text/plain; charset=utf-8", cache="no-store",
                         extra={"Location": back, "Set-Cookie": cookie})

    def owner(self, path, con, ip):
        app = self.app
        if not app.auth.enabled:
            return self.fail(404, "Esta página no existe.", api=path.startswith("/api/"))
        # Reserve a slot BEFORE verifying, in one locked step (no race between check and count,
        # fails closed when the limiter table is full). A successful login gives the slot back.
        header = self.headers.get("Authorization")
        if header and not app.auth_fail.allow(ip):
            self.close_connection = True
            return self.send(429, "Demasiados intentos.", "text/plain; charset=utf-8", extra={"Retry-After": "60"})
        if header and app.auth.ok(header):
            app.auth_fail.refund(ip)
        else:
            return self.send(401, "Se necesita usuario y contraseña.", "text/plain; charset=utf-8",
                             extra={"WWW-Authenticate": 'Basic realm="radar panel", charset="UTF-8"'})
        stats, at = app.owner_stats(con)
        usage = app.usage.report()
        if path == "/api/panel":
            return self.send_json(200, {**(stats or {}), "usage": usage, "computed_at": at if stats else None,
                                        "computing": stats is None}, cache="private, no-store")
        if stats is None:
            return self.send(200, R.panel_wait_page(usage), cache="private, no-store")
        return self.send(200, R.panel_page({**stats, "usage": usage, "computed_at": at}), cache="private, no-store")


def make_server(db_path, host, port, auth, rate_per_minute=60, index="thread", index_cache=None, skills_dir=None,
                usage_db=None):
    """index: "thread" (build in the background, refresh every jobindex.REFRESH_SECONDS), "sync" (build once
    now, for tests) or "off" (SQL path only)."""
    if not os.path.exists(db_path):
        raise SystemExit(f"DB not found: {db_path}")
    app = App(db_path, auth, rate_per_minute, skills_dir, usage_db)
    app.index.cache_path = index_cache
    if index == "thread":
        app.index.start()
    elif index == "sync":
        app.index.build()
    handler = type("BoundHandler", (Handler,), {"app": app})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    srv.request_queue_size = 32
    return srv


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if argv[:1] == ["hash"]:
        import getpass
        pw = getpass.getpass("Contraseña del panel: ")
        if len(pw) < 12:
            raise SystemExit("Usa al menos 12 caracteres.")
        if getpass.getpass("Repite: ") != pw:
            raise SystemExit("No coinciden.")
        print(make_hash(pw))
        return
    db = os.environ.get("RADAR_DB", DEFAULT_DB)
    host = os.environ.get("RADAR_HOST", "127.0.0.1")
    port = int(os.environ.get("RADAR_PORT", "8080"))
    rate = int(os.environ.get("RADAR_RATE", "60"))
    user, ph = os.environ.get("RADAR_USER"), os.environ.get("RADAR_PASS_HASH")
    if bool(user) != bool(ph):
        raise SystemExit("Set both RADAR_USER and RADAR_PASS_HASH, or neither.")
    auth = Auth(user, ph)
    site = (os.environ.get("RADAR_SITE") or "").rstrip("/")
    if site:
        if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:[0-9]+)?", site):
            raise SystemExit("RADAR_SITE must be an origin like https://jobs.chaskilabs.com")
        R.SITE = site
    srv = make_server(db, host, port, auth, rate, index_cache=os.environ.get("RADAR_INDEX_CACHE") or None,
                      skills_dir=os.environ.get("RADAR_SKILLS") or None,
                      usage_db=os.environ.get("RADAR_USAGE_DB") or None)
    srv.RequestHandlerClass.app.panel_async = True
    print(f"radar web on http://{host}:{port}  db={db}  panel={'on' if auth.enabled else 'off (404)'}",
          flush=True)
    def _stop(*_):
        raise KeyboardInterrupt  # systemd stop: leave serve_forever and flush the usage counts

    import signal
    signal.signal(signal.SIGTERM, _stop)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.RequestHandlerClass.app.usage.flush()
        srv.server_close()


if __name__ == "__main__":
    main()
