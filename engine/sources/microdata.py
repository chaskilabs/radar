"""schema.org items marked up as HTML microdata (itemscope / itemtype / itemprop), stdlib HTMLParser only.

SAP SuccessFactors Career Site Builder pages (mastalento.antamina.com, jobs.cemex.com) mark a job as
  <div itemscope itemtype="http://schema.org/JobPosting">
    <span itemprop="jobLocation" itemscope itemtype="http://schema.org/Place">
      <span itemprop="address" itemscope itemtype="http://schema.org/PostalAddress">
        <meta itemprop="addressLocality" content="Monterrey"> ... </span></span>
    <meta itemprop="datePosted" content="Thu Nov 26 00:00:00 UTC 2026">
    <h1 itemprop="title">...</h1> <span itemprop="description">...html...</span>
items() turns that into the same dict shape a JSON-LD block has ({"@type": "JobPosting", "title": ...,
"jobLocation": {"@type": "Place", "address": {...}}}), so sources/jsonld.py consumes both alike.

Values (HTML microdata rules, plus a "content" attribute on any element): meta content; a/area/link
href; img/audio/video/source/embed/iframe/track src; object data; data/meter value; time datetime;
else the element's text. Props that carry HTML (description and its siblings) keep the inner HTML,
which html_to_text reads later. A prop repeated becomes a list. Java Date strings ("Sat Nov 28
00:00:00 UTC 2026", what CSB writes) become ISO: midnight is a day only. itemref is not followed.
The page is untrusted: no URL is fetched, depth and item count are capped, values are cut.
"""
import datetime as _dt
import html as _html
import re
from html.parser import HTMLParser

MAX_PAGE = 3_000_000
MAX_ITEMS = 500
MAX_DEPTH = 400          # open elements tracked; deeper markup is ignored
MAX_VALUE = 60_000       # chars kept of one value
MAX_PROPS = 5_000        # property values recorded per page; later ones are ignored
HTML_PROPS = {"description", "responsibilities", "qualifications", "skills", "educationRequirements",
              "experienceRequirements", "jobBenefits", "incentiveCompensation", "specialCommitments"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
        "track", "wbr", "keygen"}
SRC_TAGS = {"audio", "embed", "iframe", "img", "source", "track", "video"}
HREF_TAGS = {"a", "area", "link"}
_JAVA_DATE_RX = re.compile(r"^[A-Z][a-z]{2} ([A-Z][a-z]{2}) (\d{1,2}) (\d{2}):(\d{2}):(\d{2}) (?:UTC|GMT|Z) (\d{4})$")
_MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
                                       "Nov", "Dec"), 1)}
_TAG_RX = re.compile(r"<[^>]+>")
DATE_PROPS = {"datePosted", "validThrough", "dateModified", "datePublished", "jobStartDate"}


def java_date(s):
    """'Sat Nov 28 00:00:00 UTC 2026' -> '2026-11-28' (midnight: a day); other times -> ISO UTC."""
    m = _JAVA_DATE_RX.match((s or "").strip())
    if not m or m.group(1) not in _MONTHS:
        return s
    mon, day, hh, mm, ss, year = _MONTHS[m.group(1)], int(m.group(2)), int(m.group(3)), int(m.group(4)), \
        int(m.group(5)), int(m.group(6))
    try:
        d = _dt.datetime(year, mon, day, hh, mm, ss)
    except ValueError:
        return s
    if (hh, mm, ss) == (0, 0, 0):
        return d.strftime("%Y-%m-%d")
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def _type_of(itemtype):
    """'http://schema.org/JobPosting' -> 'JobPosting' (several types -> list)."""
    ts = [t.rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1] for t in (itemtype or "").split() if t]
    return ts[0] if len(ts) == 1 else (ts or None)


def _add(item, names, value):
    for name in names:
        if name in item:
            cur = item[name]
            if isinstance(cur, list):
                cur.append(value)  # in place: rebuilding the list per value is quadratic
            else:
                item[name] = [cur, value]
        else:
            item[name] = value


class _Reader(HTMLParser):
    def __init__(self, src):
        super().__init__(convert_charrefs=True)
        self.src = src
        self.lines = [0]
        for m in re.finditer("\n", src):
            self.lines.append(m.end())
        self.stack = []   # open elements: dict(tag, item, props, start)
        self.top = []     # items that are no one's property
        self.count = 0
        self.props_n = 0  # values recorded so far (MAX_PROPS)

    def _offset(self):
        line, col = self.getpos()
        return self.lines[line - 1] + col if line - 1 < len(self.lines) else len(self.src)

    def _scope(self):
        for el in reversed(self.stack):
            if el["item"] is not None:
                return el["item"]
        return None

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs, void=True)

    def handle_starttag(self, tag, attrs, void=False):
        a = {}
        for k, v in attrs:
            if k not in a:
                a[k] = v if v is not None else ""
        props = (a.get("itemprop") or "").split()
        is_scope = "itemscope" in a and self.count < MAX_ITEMS
        parent = self._scope()
        item = None
        if is_scope:
            self.count += 1
            item = {}
            t = _type_of(a.get("itemtype"))
            if t:
                item["@type"] = t
            if props and parent is not None:
                _add(parent, props, item)
            else:
                self.top.append(item)
            props = []  # the item itself is the value
        value = None
        if props and parent is not None:
            if "content" in a:
                value = a["content"]
            elif tag in HREF_TAGS and "href" in a:
                value = a["href"]
            elif tag in SRC_TAGS and "src" in a:
                value = a["src"]
            elif tag == "object" and "data" in a:
                value = a["data"]
            elif tag in ("data", "meter") and "value" in a:
                value = a["value"]
            elif tag == "time" and "datetime" in a:
                value = a["datetime"]
            if value is not None:
                self._set(parent, props, value)
                props = []
            elif void or tag in VOID:
                self._set(parent, props, "")
                props = []
        if void or tag in VOID:
            return
        if len(self.stack) >= MAX_DEPTH:
            return
        start = self._offset() + len(self.get_starttag_text() or "")
        self.stack.append({"tag": tag, "item": item, "props": props, "parent": parent, "start": start})

    def _set(self, item, props, value):
        value = value[:MAX_VALUE]
        for p in props:
            if self.props_n >= MAX_PROPS:
                return
            self.props_n += 1
            v = java_date(value) if p in DATE_PROPS else value
            _add(item, [p], v)

    def _close(self, el, end):
        if not el["props"] or el["parent"] is None or self.props_n >= MAX_PROPS:
            return
        # cap before any stripping/unescaping: a huge element costs at most a bounded slice
        inner = self.src[el["start"]:max(el["start"], min(end, el["start"] + 4 * MAX_VALUE))]
        for p in el["props"]:
            if p in HTML_PROPS:
                v = inner.strip()
            else:
                v = " ".join(_html.unescape(_TAG_RX.sub(" ", inner)).split())
            self._set(el["parent"], [p], v)

    def handle_endtag(self, tag):
        idx = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                idx = i
                break
        if idx is None:
            return  # a stray end tag
        end = self._offset()
        while len(self.stack) > idx:
            self._close(self.stack.pop(), end)

    def finish(self):
        end = len(self.src)
        while self.stack:
            self._close(self.stack.pop(), end)


def items(page_html):
    """Top-level microdata items of a page (dicts in JSON-LD shape), in page order."""
    src = (page_html or "")[:MAX_PAGE]
    if "itemscope" not in src.lower():
        return []
    r = _Reader(src)
    try:
        r.feed(src)
        r.close()
    except Exception:  # malformed markup: keep what was read
        pass
    r.finish()
    return r.top
