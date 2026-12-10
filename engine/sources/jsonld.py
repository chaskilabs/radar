"""schema.org JobPosting from <script type="application/ld+json"> blocks (JazzHR, JOIN, company career sites).

The page is untrusted: we only json-parse the blocks and read known keys. Parsing is lenient because
hand-written career sites get JSON-LD wrong in the usual ways: several blocks per page, @graph,
top-level arrays, postings nested inside other objects (ItemList.itemListElement[].item), the block
wrapped in an HTML comment or CDATA, the whole block HTML-escaped (&quot;), raw newlines inside
strings and trailing commas. A page with no JSON-LD JobPosting is read for schema.org microdata
(itemscope/itemprop, sources/microdata.py: SAP SuccessFactors Career Site Builder) into the same shape.
"""
import html as _html
import json
import re

from sources import microdata
from textutil import html_to_text

_LD_RX = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
_TRAILING_COMMA_RX = re.compile(r",\s*([}\]])")
UNIT = {"YEAR": "year", "MONTH": "month", "HOUR": "hour"}
MAX_PAGE = 3_000_000  # chars of a page we look at
MAX_DEPTH = 8


def _loads(text):
    """json.loads with the usual repairs, or None."""
    s = (text or "").strip()
    if s.startswith("<!--"):
        s = s[4:]
    if s.endswith("-->"):
        s = s[:-3]
    s = s.strip()
    if s.startswith("<![CDATA["):
        s = s[9:]
    if s.endswith("]]>"):
        s = s[:-3]
    s = s.strip().rstrip(";")
    for cand in (s, _TRAILING_COMMA_RX.sub(r"\1", s)):
        try:
            return json.loads(cand, strict=False)  # strict=False: raw control chars inside strings
        except ValueError:
            pass
    if "&quot;" in s or "&#34;" in s:  # the whole block HTML-escaped (terminates: unescape removes them)
        return _loads(_html.unescape(s))
    return None


def blocks(page_html):
    """Every parseable JSON-LD block of a page (dict or list), in page order."""
    out = []
    for raw in _LD_RX.findall((page_html or "")[:MAX_PAGE]):
        data = _loads(raw)
        if isinstance(data, (dict, list)):
            out.append(data)
    return out


def _types(obj):
    t = obj.get("@type")
    ts = t if isinstance(t, list) else [t]
    # "JobPosting", "schema:JobPosting", "https://schema.org/JobPosting"
    return {str(x).rsplit("/", 1)[-1].rsplit(":", 1)[-1] for x in ts if isinstance(x, str)}


def _walk(node, depth=0):
    """Every dict inside node (depth first, page order)."""
    if depth > MAX_DEPTH:
        return
    if isinstance(node, list):
        for x in node:
            yield from _walk(x, depth + 1)
    elif isinstance(node, dict):
        yield node
        for v in node.values():
            if isinstance(v, (dict, list)):
                yield from _walk(v, depth + 1)


def postings(page_html):
    """All JobPosting objects of a page (from any block, @graph, array or nesting), in page order.
    Without a JSON-LD JobPosting, the page's microdata JobPosting items (same dict shape)."""
    out = []
    for b in blocks(page_html):
        for d in _walk(b):
            if "JobPosting" in _types(d) and d not in out:
                out.append(d)
    if not out:
        for it in microdata.items(page_html):
            for d in _walk(it):
                if "JobPosting" in _types(d) and d not in out:
                    out.append(d)
    return out


def job_posting(page_html):
    """First JobPosting object found in the page, or None."""
    found = postings(page_html)
    return found[0] if found else None


def item_list_urls(page_html):
    """URLs listed by schema.org ItemList blocks (itemListElement[].url or .item.url / .item.@id)."""
    out = []
    for b in blocks(page_html):
        for d in _walk(b):
            if "ItemList" not in _types(d):
                continue
            for el in _as_list(d.get("itemListElement")):
                if isinstance(el, str):
                    u = el
                elif isinstance(el, dict):
                    item = el.get("item")
                    u = el.get("url") or (item if isinstance(item, str) else None)
                    if not u and isinstance(item, dict):
                        u = item.get("url") or item.get("@id")
                else:
                    u = None
                if isinstance(u, str) and u.strip() and u.strip() not in out:
                    out.append(u.strip())
    return out


def organization_name(page_html):
    """name of the first schema.org Organization (JSON-LD block, else microdata item) of a page, or None."""
    for b in blocks(page_html) + microdata.items(page_html):
        for d in _walk(b):
            if _types(d) & {"Organization", "Corporation", "EmploymentAgency", "LocalBusiness"}:
                n = d.get("name")
                if isinstance(n, str) and n.strip():
                    return _html.unescape(n.strip())[:120]
    return None


def _as_list(x):
    return x if isinstance(x, list) else [x] if x else []


def locations(ld):
    """(location strings, country hints) from jobLocation and applicantLocationRequirements."""
    locs, hints = [], []
    for place in _as_list(ld.get("jobLocation")):
        addr = (place or {}).get("address") if isinstance(place, dict) else None
        if isinstance(addr, str):
            locs.append(addr)
            continue
        if not isinstance(addr, dict):
            continue
        country = addr.get("addressCountry")
        if isinstance(country, dict):
            country = country.get("name") or country.get("identifier")
        parts = [addr.get("addressLocality"), addr.get("addressRegion"), country]
        name = ", ".join(str(p) for p in parts if p)
        if name:
            locs.append(name)
        if isinstance(country, str) and len(country) == 2 and country.isalpha():
            hints.append(country.upper())
    for req in _as_list(ld.get("applicantLocationRequirements")):
        name = req.get("name") if isinstance(req, dict) else req
        if isinstance(name, str) and name.strip():
            locs.append(name.strip())
    return locs, hints


def _num(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        s = v.strip().replace(",", "").replace(" ", "")
        try:
            return float(s)
        except ValueError:
            return None
    return None


def salary(ld):
    """(min, max, currency, period) from baseSalary (MonetaryAmount with a QuantitativeValue), or None."""
    bs = ld.get("baseSalary")
    if isinstance(bs, list):
        bs = next((x for x in bs if isinstance(x, dict)), None)
    if not isinstance(bs, dict):
        return None
    v = bs.get("value")
    if isinstance(v, (int, float, str)) and not isinstance(v, bool):
        v = {"value": v, "unitText": bs.get("unitText")}
    if not isinstance(v, dict):
        return None
    per = UNIT.get(str(v.get("unitText") or bs.get("unitText") or "").upper())
    lo = _num(v.get("minValue") if v.get("minValue") is not None else v.get("value"))
    hi = _num(v.get("maxValue"))
    if not per or lo is None or lo <= 0:
        return None
    cur = bs.get("currency") or v.get("currency")
    return lo, (hi if hi is not None and hi >= lo else lo), (str(cur).upper()[:3] if cur else None), per


def remote(ld):
    t = ld.get("jobLocationType")
    ts = t if isinstance(t, list) else [t]
    return "remote" if any(isinstance(x, str) and x.strip().upper() == "TELECOMMUTE" for x in ts) else None


def description(ld):
    d = ld.get("description")
    if isinstance(d, list):  # microdata with itemprop="description" on several elements (careers.nemak.com)
        d = " ".join(x for x in d if isinstance(x, str))
    return html_to_text(d if isinstance(d, str) else None)
