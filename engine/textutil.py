"""Text helpers: HTML to plain text, ISO dates, salary parsing from text, dedupe keys."""
import datetime as _dt
import html as _html
import email.utils as _eut
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

DESC_CAP = 20000
_BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "table"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(h, cap=DESC_CAP):
    """Plain text from (possibly entity-escaped) HTML. Never evaluates anything."""
    if not h:
        return ""
    if "&lt;" in h and "<" not in h:  # Greenhouse sends escaped HTML
        h = _html.unescape(h)
    p = _Text()
    try:
        p.feed(h)
        p.close()
        t = "".join(p.parts)
    except Exception:
        t = re.sub(r"<[^>]+>", " ", h)
    return clean_text(t, cap)


def clean_text(t, cap=DESC_CAP):
    if not t:
        return ""
    t = t.replace("\r", "").replace(" ", " ")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t[:cap]


def iso(value):
    """ISO-8601 UTC string from an ISO string, epoch seconds or epoch milliseconds."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            v = float(value)
            if v > 1e11:
                v /= 1000.0
            return _dt.datetime.fromtimestamp(v, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        s = str(value).strip()
        if s.endswith(" UTC"):  # Recruitee: "2026-11-27 15:40:24 UTC"
            s = s[:-4]
        s = s.replace("Z", "+00:00")
        try:
            d = _dt.datetime.fromisoformat(s)
        except ValueError:  # RSS: "Wed, 02 Dec 2026 21:10:34 +0100"
            d = _eut.parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=_dt.timezone.utc)
        return d.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return str(value)[:40]


def is_date_only(value):
    """True for '2026-10-03' style values (a day, no time): posted_at is then only approx."""
    return bool(value) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value).strip()))


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------- salary ----------------
_PERIODS = {"year": "year", "years": "year", "yr": "year", "annual": "year", "annually": "year",
            "month": "month", "monthly": "month", "mo": "month", "hour": "hour", "hourly": "hour",
            "hr": "hour"}
INTERVAL_MAP = {"1 YEAR": "year", "1 MONTH": "month", "1 HOUR": "hour", "1 WEEK": None, "1 DAY": None,
                "per-year-salary": "year", "per-month-salary": "month", "per-hour-wage": "hour",
                "per-week-salary": None, "per-day-wage": None, "one-time": None}
_SYM = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "C$": "CAD", "CA$": "CAD", "A$": "AUD",
        "R$": "BRL", "S$": "SGD", "₹": "INR"}
_NUM = r"(\d{1,3}(?:[,.]\d{3})+|\d+(?:\.\d+)?)\s*([kK])?"
_CUR = r"(US\$|CA\$|C\$|A\$|R\$|S\$|\$|€|£|₹)"
_CODE = r"(USD|EUR|GBP|CAD|AUD|BRL|MXN|SGD|INR|CHF|PLN|SEK|NOK|DKK|COP|CLP|ARS|PEN|JPY)"
_SAL_RX = re.compile(
    _CUR + r"\s?" + _NUM + r"\s*(?:" + _CODE + r")?\s*(?:-|–|—|to|and)\s*" + _CUR + r"?\s?" + _NUM
    + r"\s*" + _CODE + r"?")
_PERIOD_RX = re.compile(r"(?:per|a|/|an)\s*(year|yr|annum|month|mo|hour|hr)\b|\b(annual(?:ly)?|monthly|hourly)\b", re.I)
_CTX_RX = re.compile(r"salary|compensation|pay|base|range|wage|ote|earn", re.I)


def _num(s, k):
    s = s.replace(",", "") if re.search(r",\d{3}", s) else s
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):  # 150.000 european thousands
        s = s.replace(".", "")
    v = float(s)
    return v * 1000 if k else v


def parse_salary_text(text):
    """Return (min, max, currency, period) from free text, or None. Conservative:
    needs a range, salary context words nearby, and a period that is stated or obvious."""
    if not text:
        return None
    for m in _SAL_RX.finditer(text):
        before = text[max(0, m.start() - 160):m.start()]
        after = text[m.end():m.end() + 40]
        if not _CTX_RX.search(before + after):
            continue
        try:
            lo, hi = _num(m.group(2), m.group(3)), _num(m.group(6), m.group(7))
        except ValueError:
            continue
        if lo <= 0 or hi < lo or hi > lo * 5:
            continue
        cur = m.group(4) or m.group(8) or _SYM.get(m.group(1), "USD")
        pm = _PERIOD_RX.search(after)
        period = None
        if pm:
            w = (pm.group(1) or pm.group(2) or "").lower()
            period = "year" if w.startswith(("year", "yr", "annum", "annual")) else \
                "month" if w.startswith("mo") else "hour" if w.startswith(("hour", "hr")) else None
        elif cur in ("USD", "EUR", "GBP", "CAD", "AUD", "CHF", "SGD") and lo >= 20000:
            period = "year"
        elif lo <= 300 and hi <= 500:
            period = "hour"
        if period is None:
            continue  # never store an amount whose period is unknown
        return lo, hi, cur, period
    return None


# ---------------- dedupe ----------------
_SUFFIX = re.compile(r"\b(inc|llc|ltd|limited|corp|corporation|gmbh|sa|s\.a\.|co|company|labs?|hq)\b\.?", re.I)


def norm_company(name):
    s = _SUFFIX.sub(" ", (name or "").lower())
    return re.sub(r"[^a-z0-9]+", "", s)


def norm_title(title):
    s = (title or "").lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def canonical_url(url):
    if not url:
        return None
    try:
        p = urlsplit(url.strip())
        q = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith(("utm_", "gh_src", "source", "ref"))]
        return urlunsplit((p.scheme.lower() or "https", p.netloc.lower(), p.path.rstrip("/"), urlencode(q), ""))
    except Exception:
        return url


# UTF-8 bytes read as cp1252/latin-1 leave these marks: "â€" plus a third character for a dash or quote, "Ã©" for "é".
_MOJIBAKE_RX = re.compile("[ÂÃÅâ][\u0080-¿ŒœŠšŸŽž"
                          "ƒˆ˜–—‘’‚“”„†‡"
                          "•…‰‹›€™]")


def fix_mojibake(s):
    """Undo UTF-8 text that was decoded as cp1252 or latin-1 ("BogotÃ¡" -> "Bogotá",
    "â€" plus one more mark -> a dash or quote). Only applied when the marks are present and the round trip is clean;
    anything else is returned unchanged. A U+FFFD replacement character cannot be repaired here:
    the original bytes are gone, so only a re-crawl with the right charset fixes it."""
    if not s or not _MOJIBAKE_RX.search(s):
        return s
    for enc in ("cp1252", "latin-1"):
        try:
            fixed = s.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if len(_MOJIBAKE_RX.findall(fixed)) < len(_MOJIBAKE_RX.findall(s)):
            return fixed
    return s
