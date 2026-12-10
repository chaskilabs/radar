"""Source policy as data: one place that says what we may store and show per source.

posted (per source, default for posted_precision): exact = timestamp from the ATS,
  approx = day only or relative ("Posted 3 Days Ago"), unknown = no date.
ai_train: "no" when the host sends Content-Signal ai-train=no (Teamtailor, Lever, Workable). Such
  data may be indexed and shown, never used to train models. We do not train models on job content
  at all; this field only records what each source asked for.

distribution:
  "full"      company's own ATS board. We may store and show title, location, salary, description.
  "link_only" third-party boards whose terms restrict reuse. We store only title, company,
              location_raw, eligibility + a short evidence quote, the original url and source_label.
              description_text stays empty, salary is dropped.
"""

USER_AGENT = "JobRadarResearch/0.1"
EVIDENCE_CAP_LINK_ONLY = 200

SOURCE_POLICY = {
    "ashby": {"posted": "exact", "label": "Ashby", "distribution": "full", "min_interval_s": 1.0,
              "attribution": "Job posted on the company's Ashby board"},
    "greenhouse": {"posted": "exact", "label": "Greenhouse", "distribution": "full", "min_interval_s": 1.0,
                   "attribution": "Job posted on the company's Greenhouse board"},
    "lever": {"posted": "exact", "label": "Lever", "distribution": "full", "min_interval_s": 1.0,
              "ai_train": "no",  # content signal ai-train=no: index and show only
              "attribution": "Job posted on the company's Lever board"},
    # Workable: company boards (apply.workable.com API, 4 s between requests) and the global XML feed
    # www.workable.com/boards/workable.xml, which Workable documents for job boards it does not
    # integrate with (help.workable.com article 4420464031767): read the whole file, at most once per
    # hour, gzip required, job URLs kept unaltered. robots: Content-Signal search=yes, ai-train=no.
    "workable": {"posted": "exact", "label": "Workable", "distribution": "full", "min_interval_s": 4.0,
                 "ai_train": "no", "feed_min_interval_s": 3600.0,
                 "attribution": "Job posted on the company's Workable board"},
    # Company-owned ATS boards added 2026-12-02. Robots checked per host on every run (net.Client).
    "workday": {"label": "Workday", "distribution": "full", "min_interval_s": 1.0, "posted": "approx",
                "attribution": "Job posted on the company's Workday career site"},
    "personio": {"label": "Personio", "distribution": "full", "min_interval_s": 1.0, "posted": "exact",
                 "attribution": "Job posted on the company's Personio career page"},
    "teamtailor": {"label": "Teamtailor", "distribution": "full", "min_interval_s": 1.0, "posted": "exact",
                   "ai_train": "no",  # robots Content-Signal: search=yes, ai-train=no. Index only.
                   "attribution": "Job posted on the company's Teamtailor career site"},
    "recruitee": {"label": "Recruitee", "distribution": "full", "min_interval_s": 1.0, "posted": "exact",
                  "attribution": "Job posted on the company's Recruitee career site"},
    "jazzhr": {"label": "JazzHR", "distribution": "full", "min_interval_s": 1.0, "posted": "approx",
               "attribution": "Job posted on the company's JazzHR (applytojob.com) page"},
    "join": {"label": "JOIN", "distribution": "full", "min_interval_s": 1.0, "posted": "exact",
             "attribution": "Job posted on the company's JOIN career page"},
    # Dover: robots allow the sitemaps and job pages, but pages are JS shells and the data lives
    # under /api/, which robots disallows. Census only (company and job counts), no jobs stored.
    "dover": {"label": "Dover", "distribution": "full", "min_interval_s": 1.0, "posted": "unknown",
              "attribution": "Job posted on the company's Dover page"},
    # Added 2026-12-03 (evidence and URLs in README "Fuentes nuevas (2026-12-03)").
    # Pinpoint: postings.json is documented for career sites (developers.pinpointhq.com/docs/jobs-json-endpoint).
    "pinpoint": {"label": "Pinpoint", "distribution": "full", "min_interval_s": 1.0, "posted": "unknown",
                 "attribution": "Job posted on the company's Pinpoint career site"},
    # Solides (Brazil): the JSON the company's own career page reads; terms bind paying clients only.
    "solides": {"label": "Solides", "distribution": "full", "min_interval_s": 1.0, "posted": "approx",
                "attribution": "Job posted on the company's Solides career page (vagas.solides.com.br)"},
    # BambooHR: terms 4.2 bind customers not to copy content from the Service with robots. We are not a
    # customer, but we keep the conservative mode: title, location, eligibility and link only.
    "bamboohr": {"label": "BambooHR", "distribution": "link_only", "min_interval_s": 1.0, "posted": "approx",
                 "attribution": "Job posted on the company's BambooHR career site; apply on the original posting"},
    # HiringRoom (Argentina): terms call unauthorized reproduction of site Content illegal: link_only.
    "hiringroom": {"label": "HiringRoom", "distribution": "link_only", "min_interval_s": 1.0, "posted": "unknown",
                   "attribution": "Job posted on the company's HiringRoom career site; apply on the original posting"},
    # Company career sites read through their schema.org JobPosting (sources/jsonld_site.py), added one by
    # one with crawl.py --add-jsonld after reading the site's robots.txt. 2 s between requests per site.
    # Content-Signal varies per site (niuro.io: search=yes, ai-train=no, use=reference); we index and
    # show only, never train, and show at most a 600-char summary like every full source.
    "jsonld": {"label": "Sitio de empleo", "distribution": "full", "min_interval_s": 2.0, "posted": "exact",
               "ai_train": "no",
               "attribution": "Job posted on the company's (or recruiter's) own career site"},
    # Oracle HCM Candidate Experience career sites (sources/oracle_ce.py), board oracle_ce:{host}/{site}: the JSON
    # the employer's public career site itself calls. 2 s between requests per host, robots.txt checked every run.
    # Terms review, 2026-12-04, approved by the owner for Interbank (epvw.fa.us6.oraclecloud.com, site CX_1):
    #  - Interbank's own "Condiciones de uso" page for this site
    #    (https://epvw.fa.us6.oraclecloud.com/hcmUI/CandidateExperience/es/sites/CX_1/pages/16, <title>
    #    "Condiciones de uso", og:site_name "Trabaja en Interbank") only regulates use by applicants
    #    (their application and personal data in recruitment) and has no clause on automated access,
    #    scraping or copying of the postings. Read in a browser on 2026-12-04 (the page body is rendered by
    #    JavaScript). Its whole text is two paragraphs; the scope sentence, verbatim:
    #    "Las Condiciones de uso (en adelante, “Condiciones de Uso”) regulan el acceso y uso por parte del Postulante a esta página web www.trabajaeninterbank.pe"
    #    The second paragraph only says that applicants accept these terms by registering or using the site.
    #  - interbank.pe/robots.txt allows all; the Oracle host has no robots.txt (404), so nothing is disallowed.
    # Each new Oracle CE employer needs the same check (its site's terms page and robots) before it is added.
    # Like every full source, the web shows at most a 600-char summary of the description (web/queries.py).
    "oracle_ce": {"label": "Oracle HCM", "distribution": "full", "min_interval_s": 2.0, "posted": "exact",
                  "attribution": "Job posted on the company's Oracle HCM career site"},
    # Not fetched (checked 2026-12-03): Gupy (candidate terms forbid "agregar, copiar ou duplicar"
    # job openings), Breezy (terms: no access "by any means other than our publicly supported
    # interfaces (for example, scraping)"), Buk and Factorial (robots "Disallow: /").
    # SmartRecruiters: api.smartrecruiters.com robots is "Disallow: /" for generic bots. Not fetched.
    # Placeholders: no fetchers yet. Terms restrict reuse, so only link_only is allowed.
    "getonbrd": {"label": "Get on Board", "distribution": "link_only", "min_interval_s": 1.0,
                 "attribution": "Found on Get on Board (getonbrd.com); apply on the original posting"},
    "remotive": {"label": "Remotive", "distribution": "link_only", "min_interval_s": 21600.0,
                 "attribution": "Found on Remotive (remotive.com); apply on the original posting"},
    "linkedin": {"label": "LinkedIn", "distribution": "link_only", "min_interval_s": 1.0,
                 "attribution": "Found on LinkedIn; apply on the original posting"},
}

# Boards that are not employers: aggregators and reposting services. Never crawled
# (companies.status='excluded', status_reason below); their open jobs are closed on the next connect.
# Add only with evidence; candidates without enough evidence are listed in README.md.
EXCLUDED_BOARDS = {
    ("lever", "jobgether"): "aggregator: 4,700 of 4,799 postings say 'This position is listed on behalf of a "
                            "partner company' (Jobgether reposts other employers' jobs)",
    # Reviewed 2026-12-03 on our stored open jobs (counts from data/jobs.db; agency_report.py finds more).
    ("workable", "uptalent-io"): "staffing marketplace: 272 of 661 postings use client/staffing language "
                                 "('our client' 186, 'staffing' 60); roles are placed with Uptalent's clients",
    ("lever", "bluelightconsulting"): "staff augmentation reposts: 14 distinct titles posted 1,036 times (about 74 "
                                      "copies each, one per city/country), every one says 'our clients'",
    ("recruitee", "altiussearchgroup"): "search firm: 54 of 67 postings say 'for one of our clients' / 'our client' / "
                                        "'on behalf of' ('Altius Search Group is searching for ... for one of our clients')",
    ("ashby", "onhires"): "recruitment agency: 24 of 40 postings ('We're hiring for our client, a fast-growing B2B "
                          "growth agency ...')",
    ("ashby", "pragmatike"): "recruitment agency: 56 of 63 postings say 'on behalf of' or 'Our client is ...'",
    ("ashby", "multiplymii"): "remote staffing: 43 of 46 postings say 'Our client is ...' (different end clients)",
    ("lever", "aogarciaagency"): "3,161 near-identical work-from-home insurance sales ads (156 titles, about 21 "
                                 "copies each: 'Work From Home - Family Protection Consultant')",
    ("recruitee", "eworgmbh"): "not jobs: 500 'Co-Founder (100 % remote)' calls of a founder program (123 titles, "
                               "up to 20 copies each)",
    # TransPerfect publishes the same 803 postings under three Recruitee slugs: keep 'transperfect'.
    ("recruitee", "tgs"): "duplicate of recruitee:transperfect (the same 803 postings, same URLs on transperfect.com)",
    ("recruitee", "transperfect4"): "duplicate of recruitee:transperfect (the same 803 postings, same URLs on transperfect.com)",
    # Terms forbid reuse, owner decision 2026-12-05: never use, not even link_only.
    ("jsonld", "empleos.somoscmi.com"): "terms (somoscmi.com/es/terminos-de-uso, read 2026-12-05): no part of the site "
                                        "may be incorporated in any other website; owner: do not use",
}

LINK_ONLY_KEEP = {"id", "source", "company_slug", "company_name", "title", "url", "apply_url",
                  "posted_at", "updated_at", "workplace", "location_raw", "eligibility_scope",
                  "eligibility_countries", "eligibility_regions", "timezones", "evidence",
                  "needs_review", "distribution", "source_label", "canonical_url", "dedupe_key", "posted_precision"}


def policy_for(source):
    return SOURCE_POLICY.get(source) or {"label": source, "distribution": "link_only",
                                         "min_interval_s": 1.0, "attribution": ""}


def apply_policy(job):
    """Stamp distribution/source_label and strip fields a link_only source may not keep."""
    pol = policy_for(job.get("source"))
    job["distribution"] = pol["distribution"]
    job["source_label"] = pol["label"]
    if pol["distribution"] == "link_only":
        for k in list(job):
            if k not in LINK_ONLY_KEEP:
                job[k] = None
        job["description_text"] = ""
        if job.get("evidence"):
            job["evidence"] = job["evidence"][:EVIDENCE_CAP_LINK_ONLY]
    return job
