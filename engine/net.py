"""Polite HTTP client: per-host rate limit, robots.txt, generic User-Agent, retries.

Standard library only (urllib). One request at a time; the per-host limit lets requests to
different hosts run back to back without waiting.
"""
import json
import re
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit, urlunsplit

from policy import USER_AGENT

MAX_BYTES = 40 * 1024 * 1024
_CHARSET_RX = re.compile(r"charset\s*=\s*\"?([A-Za-z0-9._:-]+)", re.I)


# Characters left as they are when percent-encoding: RFC 3986 unreserved + reserved, and "%" so an
# already-encoded URL stays the same (idempotent). Only spaces, non-ASCII and other unsafe bytes change.
_PATH_SAFE = "/%:@!$&'()*+,;=-._~"
_QUERY_SAFE = "/%:@!$&'()*+,;=-._~?"
_BAD_PCT_RX = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _idna_host(host):
    """Host in ASCII (IDNA per label); an ASCII host is only lowercased."""
    try:
        host.encode("ascii")
        return host.lower()
    except UnicodeEncodeError:
        pass
    labels = []
    for lab in host.split("."):
        try:
            lab.encode("ascii")
            labels.append(lab.lower())
        except UnicodeEncodeError:
            labels.append(lab.encode("idna").decode("ascii"))
    return ".".join(labels)


def safe_url(url):
    """The URL as urllib can send it: non-ASCII and unsafe characters in path and query
    percent-encoded as UTF-8 (a "%" not followed by two hex digits becomes "%25"), the host in IDNA.
    Idempotent: an already-encoded URL comes back unchanged. The fragment is dropped (never sent)."""
    if not url:
        return url
    p = urlsplit(url.strip())
    netloc = p.netloc
    if netloc:
        userinfo, at, hostport = netloc.rpartition("@")
        host, port = hostport, ""
        if not hostport.startswith("[") and hostport.count(":") == 1:
            host, port = hostport.split(":", 1)
            port = ":" + port
        netloc = (userinfo + at if at else "") + _idna_host(host) + port
    path = quote(_BAD_PCT_RX.sub("%25", p.path), safe=_PATH_SAFE)
    query = quote(_BAD_PCT_RX.sub("%25", p.query), safe=_QUERY_SAFE)
    return urlunsplit((p.scheme, netloc, path, query, ""))


class Body(bytes):
    """Response bytes plus the Content-Type header they came with (for the charset)."""
    content_type = ""


def charset_of(content_type, default="utf-8"):
    m = _CHARSET_RX.search(content_type or "")
    if not m:
        return default
    import codecs
    try:
        return codecs.lookup(m.group(1)).name
    except LookupError:
        return default


def decode_body(body, content_type=None):
    """Text from response bytes. Uses the charset the server declared (UTF-8 when it declares none).
    A body that is valid UTF-8 is read as UTF-8 even under a wrong latin-1 label: servers often
    send "charset=ISO-8859-1" by default for UTF-8 content, and reading that as latin-1 is mojibake."""
    if body is None:
        return None
    ct = content_type if content_type is not None else getattr(body, "content_type", "")
    cs = charset_of(ct)
    if cs in ("latin-1", "iso8859-1", "cp1252", "ascii"):
        try:
            return bytes(body).decode("utf-8")
        except UnicodeDecodeError:
            pass
    try:
        return bytes(body).decode(cs)
    except (UnicodeDecodeError, LookupError):
        return bytes(body).decode("utf-8", "replace")


def json_body(body):
    """JSON is UTF-8 by RFC 8259 (json.loads also detects UTF-16/32); a wrong charset label never
    applies. Only bytes that are not valid UTF-8 fall back to the declared charset."""
    try:
        return json.loads(bytes(body))
    except UnicodeDecodeError:
        return json.loads(decode_body(body))


class Robots:
    def __init__(self, text, agent):
        self.rules = []  # (allow:bool, pattern)
        self.delay = None
        self.signals = {}  # Content-Signal, e.g. {"ai-train": "no"}
        groups, cur, in_rules = [], None, False
        for raw in (text or "").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            k, v = [x.strip() for x in line.split(":", 1)]
            k = k.lower()
            if k == "user-agent":
                if cur is None or in_rules:
                    cur = {"agents": [], "rules": [], "delay": None, "signals": {}}
                    groups.append(cur)
                    in_rules = False
                cur["agents"].append(v.lower())
            elif cur is not None and k in ("allow", "disallow"):
                in_rules = True
                if v:
                    cur["rules"].append((k == "allow", v))
            elif cur is not None and k == "crawl-delay":
                in_rules = True
                try:
                    cur["delay"] = float(v)
                except ValueError:
                    pass
            elif cur is not None and k == "content-signal":
                in_rules = True
                for part in v.split(","):
                    if "=" in part:
                        a, b = part.split("=", 1)
                        cur["signals"][a.strip().lower()] = b.strip().lower()
        agent = agent.lower().split("/")[0]
        chosen = [g for g in groups if any(a != "*" and a in agent for a in g["agents"])] or                  [g for g in groups if "*" in g["agents"]]
        for g in chosen:
            self.rules += g["rules"]
            self.signals.update(g["signals"])
            if g["delay"] is not None:
                self.delay = g["delay"]
        # Patterns compare against the percent-encoded path the client sends (RFC 9309 2.2.2)
        self._rx = [(allow, pat, _pattern_rx(quote(_BAD_PCT_RX.sub("%25", pat), safe=_QUERY_SAFE + "*")))
                    for allow, pat in self.rules]

    def allowed(self, path):
        """RFC 9309: the longest matching pattern wins, Allow wins a tie. Supports * and $."""
        best = None  # (length, allow)
        for allow, pat, rx in self._rx:
            if rx.match(path):
                key = (len(pat), allow)
                if best is None or key > best:
                    best = key
        return True if best is None else best[1]


def _pattern_rx(pat):
    end = pat.endswith("$")
    body = pat[:-1] if end else pat
    rx = ".*".join(re.escape(part) for part in body.split("*"))
    return re.compile(rx + ("$" if end else ""))


class Client:
    def __init__(self, user_agent=USER_AGENT, min_interval=1.0, timeout=30, respect_robots=True,
                 retries=2, verbose=False):
        self.ua = user_agent
        self.min_interval = min_interval
        self.timeout = timeout
        self.respect_robots = respect_robots
        self.retries = retries
        self.verbose = verbose
        self._last = {}
        self._robots = {}
        self._dead = set()  # hosts that do not resolve
        self.requests = 0

    def _wait(self, host):
        gap = self.min_interval
        rb = self._robots.get(host)
        if rb is not None and rb.delay:
            gap = max(gap, min(rb.delay, 10.0))
        last = self._last.get(host)
        if last is not None:
            d = gap - (time.monotonic() - last)
            if d > 0:
                time.sleep(d)
        self._last[host] = time.monotonic()

    def _raw(self, url, method="GET", data=None, headers=None):
        url = safe_url(url)
        host = urlsplit(url).netloc
        if host in self._dead:
            return -1, None
        h = {"User-Agent": self.ua, "Accept": "application/json, text/plain, */*"}
        h.update(headers or {})
        attempt = 0
        while True:
            self._wait(host)
            self.requests += 1
            req = urllib.request.Request(url, data=data, headers=h, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    body = r.read(MAX_BYTES + 1)
                    if len(body) > MAX_BYTES:
                        return -2, None
                    out = Body(body)
                    out.content_type = r.headers.get("Content-Type", "") if r.headers else ""
                    return r.status, out
            except urllib.error.HTTPError as e:
                status = e.code
                retry_after = e.headers.get("Retry-After") if e.headers else None
                e.close()
                if status in (429, 500, 502, 503, 504) and attempt < self.retries:
                    attempt += 1
                    try:
                        delay = float(retry_after)
                    except (TypeError, ValueError):
                        delay = 5.0 * attempt
                    time.sleep(min(delay, 30.0))
                    continue
                return status, None
            except Exception as e:  # timeout, DNS, reset
                reason = getattr(e, "reason", None)
                if isinstance(reason, socket.gaierror) or isinstance(e, socket.gaierror):
                    self._dead.add(host)  # no such host (unknown tenant subdomain): never retry
                    return -1, None
                if attempt < self.retries:
                    attempt += 1
                    time.sleep(3.0 * attempt)
                    continue
                if self.verbose:
                    print("  net error", url, type(e).__name__)
                return -1, None

    def robots(self, url):
        p = urlsplit(safe_url(url))
        host = p.netloc
        if host not in self._robots:
            status, body = self._raw(f"{p.scheme}://{host}/robots.txt", headers={"Accept": "text/plain"})
            text = decode_body(body) if status == 200 and body else ""
            if status == 200 and "<html" in text[:300].lower():
                text = ""  # an HTML error page is not a robots file
            self._robots[host] = Robots(text, self.ua)
        return self._robots[host]

    def request(self, url, method="GET", data=None, headers=None):
        """Return (status, body_bytes). status -3 means blocked by robots.txt. The URL is sent
        percent-encoded (safe_url), and robots.txt rules match that encoded path (RFC 9309)."""
        url = safe_url(url)
        if self.respect_robots:
            p = urlsplit(url)
            path = p.path + ("?" + p.query if p.query else "")
            if not self.robots(url).allowed(path):
                return -3, None
        return self._raw(url, method, data, headers)

    def open_stream(self, url, headers=None):
        """Open a streaming response (for big sitemaps). Caller must close it. Raises FetchError."""
        url = safe_url(url)
        if self.respect_robots:
            p = urlsplit(url)
            if not self.robots(url).allowed(p.path + ("?" + p.query if p.query else "")):
                raise FetchError(-3, url)
        host = urlsplit(url).netloc
        h = {"User-Agent": self.ua, "Accept": "application/xml, text/xml, */*"}
        h.update(headers or {})
        self._wait(host)
        self.requests += 1
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=self.timeout)
        except urllib.error.HTTPError as e:
            e.close()
            raise FetchError(e.code, url)
        except Exception:
            raise FetchError(-1, url)

    def get_text(self, url, accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"):
        status, body = self.request(url, headers={"Accept": accept})
        if status != 200 or body is None:
            return status, None
        return status, decode_body(body)

    def get_json(self, url):
        status, body = self.request(url)
        if status != 200 or body is None:
            return status, None
        try:
            return status, json_body(body)
        except ValueError:
            return -4, None

    def post_json(self, url, payload):
        data = json.dumps(payload).encode("utf-8")
        status, body = self.request(url, "POST", data, {"Content-Type": "application/json",
                                                        "Accept": "application/json"})
        if status != 200 or body is None:
            return status, None
        try:
            return status, json_body(body)
        except ValueError:
            return -4, None


_default = None


def default_client():
    global _default
    if _default is None:
        _default = Client()
    return _default


class FetchError(Exception):
    def __init__(self, status, url):
        super().__init__(f"HTTP {status} for {url}")
        self.status = status
