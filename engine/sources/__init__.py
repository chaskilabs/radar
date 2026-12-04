"""One module per ATS. Each exposes fetch(slug, client=None) -> list of raw postings,
normalize(raw, slug) -> Job dict, and probe(slug, client) -> (status, board_name).
Sitemap-driven sources (jazzhr, join, dover) also expose company enumeration from the sitemap.
jsonld (company career sites) and oracle_ce set USES_DB: crawl passes con= for config and page/detail cache.
"""
from sources import ashby, greenhouse, lever, workable
from sources import workday, personio, teamtailor, recruitee, jazzhr, join, dover
from sources import pinpoint, solides, bamboohr, hiringroom, jsonld_site, oracle_ce

REGISTRY = {"ashby": ashby, "greenhouse": greenhouse, "lever": lever, "workable": workable,
            "workday": workday, "personio": personio, "teamtailor": teamtailor, "recruitee": recruitee,
            "jazzhr": jazzhr, "join": join, "dover": dover,
            "pinpoint": pinpoint, "solides": solides, "bamboohr": bamboohr, "hiringroom": hiringroom,
            "jsonld": jsonld_site, "oracle_ce": oracle_ce}
