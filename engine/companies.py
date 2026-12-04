"""Company discovery: YC hiring list -> guess ATS board slugs -> confirm with one GET each.

Results are cached in the `companies` table so a company is probed only once.
Usage: python companies.py --limit 50 [--ats ashby,greenhouse,lever] [--db data/jobs.db]
"""
import argparse
import sys
import json
import re
from urllib.parse import urlsplit

import db as dbm
from net import Client
from sources import REGISTRY

YC_URL = "https://yc-oss.github.io/api/companies/hiring.json"
DEFAULT_ATS = ["ashby", "greenhouse", "lever"]
EU_ATS = ["personio", "teamtailor", "recruitee"]  # European ATS: probe YC companies in Europe first
_EUROPE_RX = re.compile(r"europe|united kingdom|germany|france|spain|sweden|netherlands|switzerland|"
                        r"ireland|denmark|norway|finland|poland|portugal|italy|austria|belgium|estonia", re.I)

# Workday has no global sitemap and tenants cannot be guessed from a name (wdN cluster + site id).
# Public career sites of large employers, each confirmed by one probe before crawling.
WORKDAY_SEEDS = [
    "nvidia.wd5/NVIDIAExternalCareerSite", "salesforce.wd12/External_Career_Site",
    "adobe.wd5/external_experienced", "intel.wd1/External", "cisco.wd5/Cisco_Careers",
    "mastercard.wd1/CorporateCareers", "workday.wd5/Workday", "crowdstrike.wd5/crowdstrikecareers",
    "paypal.wd1/jobs", "hp.wd5/ExternalCareerSite", "dell.wd1/External", "target.wd5/targetcareers",
    "walmart.wd5/WalmartExternal", "disney.wd5/disneycareer", "autodesk.wd1/Ext", "3m.wd1/Search",
    "pfizer.wd1/PfizerCareers", "redhat.wd5/jobs", "zoom.wd5/Zoom", "motorolasolutions.wd5/Careers",
    "gm.wd5/Careers_GM", "broadinstitute.wd1/broad_institute", "capitalone.wd12/Capital_One",
    "equinix.wd1/External", "snapchat.wd1/snap", "kla.wd1/Search", "analogdevices.wd1/External",
    "travelers.wd5/External", "bdx.wd1/EXTERNAL_CAREER_SITE_USA", "ghr.wd1/Lateral-US",
]


def load_yc(client, url=YC_URL):
    """Yield small dicts (name, slug, website, regions) from the YC hiring list."""
    status, body = client.request(url)
    if status != 200 or not body:
        raise RuntimeError(f"YC list HTTP {status}")
    data = json.loads(body)
    del body
    for c in data:
        yield {"name": c.get("name") or "", "slug": c.get("slug") or "", "website": c.get("website") or "",
               "regions": c.get("regions") or []}


def guesses(c, max_n=3):
    out = []
    name = (c.get("name") or "").lower()
    cands = [c.get("slug"), re.sub(r"[^a-z0-9]", "", name), re.sub(r"[^a-z0-9]+", "-", name).strip("-")]
    host = urlsplit(c.get("website") or "").netloc.lower()
    if host:
        host = host[4:] if host.startswith("www.") else host
        cands.append(host.split(".")[0])
    for s in cands:
        s = (s or "").strip().lower()
        if s and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", s) and s not in out:
            out.append(s)
    return out[:max_n]


def probe_company(con, client, c, ats_list, grp=""):
    """Try each slug guess on each ATS; stop at the first board that answers 200.
    Returns (ats, slug, board_name) or None."""
    for slug in guesses(c):
        for ats in ats_list:
            row = con.execute("SELECT status, board_name FROM companies WHERE ats=? AND slug=?", (ats, slug)).fetchone()
            if row:
                if row[0] == "found":
                    return ats, slug, row[1]
                continue
            status, board_name = REGISTRY[ats].probe(slug, client)
            st = "found" if status == 200 else "not_found" if status == 404 else \
                "blocked" if status == -3 else "error"
            dbm.save_company(con, ats, slug, st, status, c.get("slug"), c.get("name"), board_name, c.get("website"))
            con.commit()
            if st == "found":
                return ats, slug, board_name
    # remember that this YC company was tried and nothing matched
    dbm.save_company(con, "none", "yc:" + (c.get("slug") or c.get("name")) + grp, "not_found", None,
                     c.get("slug"), c.get("name"), None, c.get("website"))
    con.commit()
    return None


def _group(ats_list):
    return "" if sorted(ats_list) == sorted(DEFAULT_ATS) else "@" + ",".join(sorted(ats_list))


def discover(con, client, limit, ats_list=None, remote_first=False, log=print, europe_first=False):
    """Probe up to `limit` YC companies not yet probed for this ATS group. Yields (company, hit)."""
    ats_list = ats_list or DEFAULT_ATS
    grp = _group(ats_list)
    if not grp:  # original behaviour: a YC company is probed once for the default ATS
        done = {r[0] for r in con.execute("SELECT DISTINCT yc_slug FROM companies WHERE yc_slug IS NOT NULL "
                                          "AND (ats IN ('ashby','greenhouse','lever','workable') "
                                          "OR (ats = 'none' AND slug NOT LIKE '%@%'))")}
    else:
        marks = ",".join("?" for _ in ats_list)
        done = {r[0] for r in con.execute(f"SELECT DISTINCT yc_slug FROM companies WHERE yc_slug IS NOT NULL "
                                          f"AND ats IN ({marks})", ats_list)}
        done |= {r[0][3:-len(grp)] for r in con.execute(
            "SELECT slug FROM companies WHERE ats='none' AND slug LIKE ?", ("yc:%" + grp,))}
    pool = load_yc(client)
    if remote_first or europe_first:  # small: only keeps the four fields per company
        pool = sorted(pool, key=lambda c: (
            not (europe_first and any(_EUROPE_RX.search(r) for r in c["regions"])),
            not (remote_first and any("remote" in r.lower() for r in c["regions"]))))
    n = 0
    for c in pool:
        if n >= limit:
            break
        if not c["slug"] or c["slug"] in done:
            continue
        n += 1
        hit = probe_company(con, client, c, ats_list, grp)
        log(f"[{n}/{limit}] {c['name'][:40]:40s} -> {hit[0] + ':' + hit[1] if hit else 'no board'}")
        yield c, hit


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console is cp1252
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--ats", default=",".join(DEFAULT_ATS))
    ap.add_argument("--db", default=dbm.DEFAULT_DB)
    ap.add_argument("--remote-first", action="store_true")
    a = ap.parse_args()
    con = dbm.connect(a.db)
    client = Client()
    found = sum(1 for _, hit in discover(con, client, a.limit, a.ats.split(","), a.remote_first) if hit)
    print(f"found {found} boards; requests {client.requests}")


if __name__ == "__main__":
    main()
