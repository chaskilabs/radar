"""Workable global XML feed: every job that Workable customers publish on the Workable job board.

URL: https://www.workable.com/boards/workable.xml (Indeed-style <source><job>...</job></source>).
Workable documents it for job boards it does not integrate with (help.workable.com, article
4420464031767): read the whole file and filter on our side, at most one request per hour, gzip
required (a request without Accept-Encoding gets 403), job URLs must not be altered.
robots.txt of www.workable.com allows /boards/ (Content-Signal: search=yes, ai-train=no).

The file is large, so it is streamed: gzip -> xml.etree.iterparse, one <job> element at a time, each
element cleared after use. Memory stays at one job plus the batch being written.
A DOCTYPE/ENTITY declaration in the prolog is refused (the feed never needs a DTD).
"""
import datetime as _dt
import gzip
import re
import unicodedata
import zlib
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from sources.common import build_job
from textutil import html_to_text, parse_salary_text

SOURCE = "workable"
FEED_URL = "https://www.workable.com/boards/workable.xml"
FIELDS = ("title", "date", "referencenumber", "url", "company", "city", "state", "country", "remote",
          "description", "jobtype", "category", "website", "education", "experience")
_CODE_RX = re.compile(r"/j/([A-Za-z0-9]+)/?$")


class _NoDTD:
    """File-like wrapper that refuses a DOCTYPE/ENTITY declaration in the first 64 KB."""

    def __init__(self, f):
        self.f, self.seen = f, 0

    def read(self, n=-1):
        b = self.f.read(n if n and n > 0 else 65536)
        if self.seen < 65536 and b:
            up = b.upper()
            if b"<!DOCTYPE" in up or b"<!ENTITY" in up:
                raise ET.ParseError("DTD/ENTITY declarations are not accepted")
        self.seen += len(b or b"")
        return b


MAX_FEED_BYTES = 3 * 1024 ** 3  # compressed download cap


def open_feed(client, url=FEED_URL, spool=True):
    """Robots checked by the client. Returns (closeable, file-like of XML bytes, downloaded_ok).
    spool=True: the compressed body is first copied to an anonymous temp file (1 MB at a time, so
    memory stays flat), then parsed from disk. Parsing while downloading is too slow a reader: on
    2026-12-03 the server cut the connection after ~2 min (20,071 jobs). A cut download still
    parses what arrived, but the XML is then incomplete, so nothing closes."""
    import http.client
    import tempfile
    resp = client.open_stream(url, headers={"Accept-Encoding": "gzip", "Accept": "application/xml"})
    enc = (resp.headers.get("Content-Encoding") or "").lower() if resp.headers else ""
    src, ok = resp, True
    if spool:
        tmp = tempfile.TemporaryFile()
        n = 0
        try:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                n += len(chunk)
                if n > MAX_FEED_BYTES:
                    ok = False
                    break
                tmp.write(chunk)
        except (OSError, http.client.HTTPException):
            ok = False
        finally:
            resp.close()
        tmp.seek(0)
        if tmp.read(2) == b"\x1f\x8b":  # gzip body without a Content-Encoding header (application/gzip)
            enc = enc or "gzip"
        tmp.seek(0)
        src = tmp
    return src, (gzip.GzipFile(fileobj=src) if "gzip" in enc else src), ok


class FeedReader:
    """Iterate jobs as dicts of stripped strings. `complete` turns True only when the closing
    </source> was parsed, so a cut stream never closes anything."""

    def __init__(self, stream):
        self.stream = _NoDTD(stream)
        self.complete = False
        self.count = 0

    def __iter__(self):
        root = None
        for ev, el in ET.iterparse(self.stream, events=("start", "end")):
            if ev == "start":
                if root is None:
                    root = el
                continue
            if el.tag == "job":
                rec = {}
                for ch in el:
                    if ch.tag in FIELDS:
                        rec[ch.tag] = (ch.text or "").strip()
                el.clear()
                if root is not None:
                    root.clear()  # drop finished <job> elements from the tree
                self.count += 1
                yield rec
            elif el is root:
                self.complete = True


def shortcode(rec):
    m = _CODE_RX.search(rec.get("url") or "")
    return (m.group(1) if m else (rec.get("referencenumber") or "")).upper() or None


def slug_for(rec):
    """Stable board key for a feed company (the feed has no account slug): normalized company name,
    else the website's first host label, else a checksum of the name (non-Latin names)."""
    name = unicodedata.normalize("NFKD", rec.get("company") or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
    if not s:
        host = re.sub(r"^https?://(www\.)?", "", (rec.get("website") or "").lower()).split("/")[0]
        s = re.sub(r"[^a-z0-9]+", "-", host.split(".")[0]).strip("-")
    if not s and rec.get("company"):
        s = "co-%08x" % zlib.crc32(rec["company"].strip().encode("utf-8"))
    return s[:80] or None


def feed_date(s):
    """'Wed, 28 Jul 2021 10:24:17 UTC' -> '2021-07-28T10:24:17Z'."""
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s.replace(" UTC", " +0000"))
    except (TypeError, ValueError, IndexError):
        return None
    if d is None:
        return None
    if d.tzinfo is not None:
        d = d.astimezone(_dt.timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize(rec, slug, company_name=None):
    code = shortcode(rec)
    url = rec.get("url") or None  # never altered (Workable's rule)
    locs = [", ".join(x for x in (rec.get("city"), rec.get("state"), rec.get("country")) if x)]
    cc = (rec.get("country") or "").upper()
    remote = (rec.get("remote") or "").lower() == "true"
    text = html_to_text(rec.get("description"))
    return build_job(
        SOURCE, slug, code, title=rec.get("title"), company_name=company_name or rec.get("company"),
        department=rec.get("category") or None, employment_type=rec.get("jobtype") or None,
        url=url, apply_url=url, posted_at=feed_date(rec.get("date")), updated_at=None,
        workplace="remote" if remote else None, locations=[l for l in locs if l],
        description=text, salary=parse_salary_text(text),
        country_hints=[cc] if len(cc) == 2 else [],
        # a remote job's listed country is often only an anchor, as on Workable boards
        anchor_only=remote)
