"""Display names for companies: what the site shows instead of an ATS slug or Workday tenant.

Priority (display_name):
  1. Workday: the curated WORKDAY_NAMES entry for the tenant (a brand, not a legal entity).
  2. A real name from the caller (YC name, ATS board name, JSON-LD hiringOrganization, page title).
     For Workday it is a per-job legal entity ("0020 PayPal, Inc."), so its numeric/code prefix
     is dropped.
  3. prettify(slug): "acme-labs" -> "Acme Labs". Only when nothing better exists.
A name equal to the slug (or to the Workday tenant) and written in lowercase counts as "no name".
"""
import re

# Workday tenant -> brand (not the per-job legal entity). Checked against the tenant's own career
# site (og:description of https://{tenant}.wdN.myworkdayjobs.com/{site}) or the hiringOrganization
# names Workday returned for that tenant's postings (stored in jobs.db).
WORKDAY_NAMES = {
    # verified 2026-12-03: name in the tenant's career-site og:description (site) and/or in the
    # hiringOrganization of its postings (org, e.g. "0020 PayPal, Inc.")
    "nvidia": "NVIDIA",                      # site, org "2100 NVIDIA USA"
    "salesforce": "Salesforce",              # site, org "100 Salesforce, Inc."
    "adobe": "Adobe",                        # site, org "ADUS-Adobe Inc."
    "intel": "Intel",                        # site
    "cisco": "Cisco",                        # site sidebar "Why Cisco?"
    "mastercard": "Mastercard",              # org "Ireland: Mastercard Ireland Limited"
    "workday": "Workday",                    # site, org "Workday, Inc."
    "crowdstrike": "CrowdStrike",            # site, org "CrowdStrike, Inc."
    "paypal": "PayPal",                      # site, org "0020 PayPal, Inc."
    "hp": "HP",                              # site "A career at HP"
    "target": "Target",                      # org "1001 Target Corporation" (site answered 429)
    "disney": "Disney",                      # org "5014 Disney Entertainment & Sports LLC" (site 429)
    "autodesk": "Autodesk",                  # site, org "Autodesk Australia Pty"
    "3m": "3M",                              # site, org "USA 3M Company"
    "pfizer": "Pfizer",                      # site, org "S73 Pfizer Investment Co., Ltd. China"
    "redhat": "Red Hat",                     # site, org "Red Hat, LLC"
    "zoom": "Zoom",                          # site
    "motorolasolutions": "Motorola Solutions",  # site, org "100000 Motorola Solutions, Inc."
    "broadinstitute": "Broad Institute",     # site <title> "Careers | Broad Institute"
    "capitalone": "Capital One",             # site
    "equinix": "Equinix",                    # org "00104 Equinix LLC" (site 429)
    "snapchat": "Snap",                      # site "what it's like to work at Snap"
    "kla": "KLA",                            # site "posing as KLA employees"
    "analogdevices": "Analog Devices",       # site "Analog Devices, Inc. (NASDAQ: ADI)"
    "travelers": "Travelers",                # site
    "bdx": "BD",                             # site "all of us at BD"
    "ghr": "Bank of America",                # site: Lateral-US is Bank of America's careers site
    # unverified (site answered 429/500 on every try, no postings stored): clean capitalization
    "dell": "Dell",
    "walmart": "Walmart",
    "gm": "GM",
}

# "0020 PayPal, Inc.", "S73 Pfizer ...", "8LI PFIZER ...", "ADUS-Adobe Inc.", "Chile: Mastercard Chile"
_LEGAL_PREFIX = re.compile(r"^(?:(?=[A-Za-z]{0,3}\d)[A-Za-z0-9]{3,6}\s+|[A-Z]{4}-|[A-Z][A-Za-z ]{1,30}:\s+)")
_WORD_SPLIT = re.compile(r"[-_.\s]+")
# board titles: "HackerRank Careers", "Acme - Jobs", "Acme | Career Site"
_BOARD_SUFFIX = re.compile(r"(?:\s+[-|:]\s*(?:careers?(?:\s+(?:page|site))?|jobs|job\s+board)"
                           r"|\s+careers(?:\s+(?:page|site))?|\s+career\s+(?:page|site))\s*$", re.I)


def workday_tenant(slug):
    return (slug or "").split("/", 1)[0].split(".", 1)[0].lower()


def prettify(slug):
    """Readable name from a slug: 'acme-labs' -> 'Acme Labs', 'p4b' -> 'P4B', '3m' -> '3M'.
    A host slug ('acme.jobs.personio.com') uses its first label."""
    s = (slug or "").strip()
    if "/" in s or ("." in s and not s.startswith(".")):
        s = s.split("/", 1)[0].split(".", 1)[0]
    words = []
    for w in _WORD_SPLIT.split(s):
        if not w:
            continue
        if any(ch.isdigit() for ch in w) and len(w) <= 4:
            words.append(w.upper())
        else:
            words.append(w[:1].upper() + w[1:])
    return " ".join(words) or (slug or "")


def is_slugish(name, slug):
    """True when `name` is really just the slug or tenant (no real name was known)."""
    n = (name or "").strip()
    if not n:
        return True
    if n != n.lower():  # someone wrote capitals: a real name ("binderholz" stays slug-like)
        return False
    keys = {(slug or "").lower(), workday_tenant(slug), prettify(slug).lower()}
    first = (slug or "").split("/", 1)[0].split(".", 1)[0].lower()
    keys.add(first)
    return n.lower() in keys


def clean_legal(name):
    """Drop Workday entity codes: '0020 PayPal, Inc.' -> 'PayPal, Inc.'."""
    n = (name or "").strip()
    m = _LEGAL_PREFIX.match(n)
    if m and len(n) > m.end():
        n = n[m.end():].strip()
    return n


def clean_board(name):
    """Drop a trailing 'Careers' / 'Jobs' / 'Career Site' from a board title."""
    n = (name or "").strip()
    c = _BOARD_SUFFIX.sub("", n).strip()
    return c if c else n


def display_name(source, slug, name=None):
    """Name to store and show for a job of `source` on board `slug`; see the module docstring."""
    if source == "workday":
        brand = WORKDAY_NAMES.get(workday_tenant(slug))
        if brand:
            return brand
        if name and not is_slugish(name, slug):
            return clean_legal(name)
        return prettify(workday_tenant(slug))
    if name and not is_slugish(name, slug):
        return clean_board(name)
    return prettify(slug)
