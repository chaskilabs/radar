"""Streaming sitemap reader: yields (loc, lastmod) without holding the file in memory.

JazzHR's feed 0 is ~19 MB; this reads it in 64 KB chunks and keeps only the unparsed tail.
Only fixed regexes are applied to the text; nothing in it is followed except by the caller.
"""
import html
import re

from net import FetchError

_URL_RX = re.compile(rb"<(url|sitemap)>(.*?)</\1>", re.S)
_LOC_RX = re.compile(rb"<loc>\s*(.*?)\s*</loc>", re.S)
_MOD_RX = re.compile(rb"<lastmod>\s*(.*?)\s*</lastmod>", re.S)
CHUNK = 64 * 1024


def parse_entries(buf):
    """Parse complete <url>/<sitemap> blocks from bytes. Returns (entries, unparsed_tail)."""
    out, end = [], 0
    for m in _URL_RX.finditer(buf):
        block = m.group(2)
        loc = _LOC_RX.search(block)
        if loc:
            mod = _MOD_RX.search(block)
            out.append((html.unescape(loc.group(1).decode("utf-8", "replace")),
                        mod.group(1).decode("ascii", "replace") if mod else None))
        end = m.end()
    tail = buf[end:]
    if len(tail) > 1024 * 1024:  # a broken file must not grow the buffer forever
        tail = tail[-4096:]
    return out, tail


def iter_sitemap(client, url):
    """Yield (loc, lastmod) from a sitemap or sitemap index URL, streamed. Raises FetchError."""
    resp = client.open_stream(url)
    try:
        if resp.status != 200:
            raise FetchError(resp.status, url)
        buf = b""
        while True:
            chunk = resp.read(CHUNK)
            if not chunk:
                break
            entries, buf = parse_entries(buf + chunk)
            for e in entries:
                yield e
        entries, _ = parse_entries(buf)
        for e in entries:
            yield e
    finally:
        resp.close()


def iter_file(path):
    """Same as iter_sitemap but from a local file (tests, fixtures)."""
    with open(path, "rb") as f:
        buf = b""
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            entries, buf = parse_entries(buf + chunk)
            yield from entries
        yield from parse_entries(buf)[0]
