# radar

A job search engine that reads openings straight from employers' own career sites, focused on Latin America.
Live at **https://jobs.chaskilabs.com** (the site itself is in Spanish).

Source available for review only. This is not open source; see [LICENSE](LICENSE).

## What it does

- **Reads jobs at the source.** More than 15 applicant tracking platforms (Greenhouse, Lever, Ashby, Workable, Workday, Personio, Teamtailor, Recruitee, Oracle HCM, SAP SuccessFactors and others), plus any company career site that publishes standard `schema.org/JobPosting` data (JSON-LD or microdata).
- **Respects its sources.** Checks `robots.txt` on every run, paces requests per host, and never uses portals whose terms forbid it. Each listing shows a short summary and links to the official application page.
- **Keeps the list clean.** Closes listings that disappear, flags ghost postings (reposted or open for months), detects scam signals and excludes agencies that flood duplicate ads.
- **Classifies without AI.** Skills (ESCO taxonomy plus curated terms), functional area and specialty (17 areas with a related-area map) and job level (internship to executive), with rules for Spanish, English and Portuguese. Each classifier has a blind-labeled evaluation set under `engine/tests/*_eval`.
- **CV matching ("Ofertas para ti").** Drop a CV and see the openings that fit, with the reasons. The CV is parsed **in the browser** (column-aware PDF, DOCX, DOC, ODT, RTF, HTML, plain text, and photos or scans via OCR) and is never sent to the server: only an anonymous profile of taxonomy ids is.
- **No page reloads.** Country, workplace, date, area and level filters update the list in place.

## Architecture

Python 3 standard library only, SQLite in WAL mode, no frameworks.

```
engine/   crawling, sources, quality, skills, areas and levels (incremental, time-boxed passes)
web/      http.server app, in-memory index with an on-disk cache, server-rendered pages, dependency-free JS
deploy/   systemd units (web, crawl every 15 min, daily backup) and packaging
```

See [engine/README.md](engine/README.md) for sources, crawl rules and the data model.

## Source scout agent

`.claude/agents/source-scout.md` is a Claude Code subagent that finds new job sources (company career sites and ATS boards, LATAM focus). For each candidate it checks `robots.txt` and the terms of service, confirms real open jobs and structured data, runs one bounded local test crawl, and writes a ranked, evidence-backed report. It never deploys and never touches production. Candidates that fail the checks are listed with the reason so nobody re-checks them.

## Tests

```
cd engine && python -m pytest -q tests
cd web && python -m pytest -q tests
```

The public-domain paintings used by the design are not in the repository (`python web/tools/atlas_download.py`); without them, the tests that need them are skipped.

## License

Viewing and evaluation only. Using, copying, modifying or redistributing this code requires written permission from Chaski Labs. Third-party components keep their own licenses. Details in [LICENSE](LICENSE).

Contact: hello@chaskilabs.com
