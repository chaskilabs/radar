# Job data engine (v0, local)

Collects public job postings from company ATSs, normalizes them and classifies who can apply (country or region), storing the exact quote from the posting that justifies it.

Sources: Ashby, Greenhouse, Lever, Workable, Workday, Personio, Teamtailor, Recruitee, JazzHR, JOIN, Pinpoint, Solides (Brazil), BambooHR, HiringRoom (Argentina) and Oracle HCM Candidate Experience (`oracle_ce`, Interbank). BambooHR and HiringRoom are `link_only`. Dover only as a census (see below). SmartRecruiters is not used: its API has `Disallow: /` for generic bots.

- Python 3, standard library only (`urllib`, `json`, `sqlite3`, `html.parser`, `xml.etree`). Designed to be ported later to a Cloudflare Worker.
- Low memory: one board at a time per thread (one thread per ATS in `--due`), one transaction per board, Lever paginated by 100, Workday by 20, sitemaps read as a stream (64 KB per block; JazzHR feed 0 weighs 19 MB and is never loaded whole).
- Politeness: at most 1 request per second per host, User-Agent `JobRadarResearch/0.1` with no personal data, respects robots.txt (with `*` and `$` wildcards, and `Crawl-delay`) on every run.
- Posting text is untrusted data: only fixed regexes are applied to it and quotes are copied. Nothing it says is ever executed or followed. XML is parsed without DTD: a feed with `<!DOCTYPE` or `<!ENTITY` is rejected.

## Files

| File | What it does |
|---|---|
| `sources/workable_feed.py` | Workable global XML feed (`www.workable.com/boards/workable.xml`): every posting published by Workable customers. Read as a stream (gzip + `iterparse`, one `<job>` at a time), at most once per hour |
| `sources/ashby.py`, `greenhouse.py`, `lever.py`, `workable.py` | `fetch(slug)` returns the raw postings, `normalize(raw, slug)` returns a Job, `probe(slug, client)` confirms whether the board exists |
| `sources/workday.py` | `POST /wday/cxs/{tenant}/{site}/jobs` (20 per page) + detail per posting. slug `tenant.wdN/site` |
| `sources/personio.py` | XML feed `https://{slug}.jobs.personio.de/xml` |
| `sources/teamtailor.py` | RSS `https://{slug}.teamtailor.com/jobs.rss` |
| `sources/recruitee.py` | `https://{slug}.recruitee.com/api/offers/` |
| `sources/jazzhr.py` | Companies from the public JazzHR sitemap; listing `{slug}.applytojob.com/apply` + JSON-LD of each posting |
| `sources/join.py` | Companies from `join.com/companies/sitemap.xml`; data embedded in the company page and in each posting page |
| `sources/dover.py` | Census from the Dover sitemap (companies and number of postings). Does not store postings |
| `sources/pinpoint.py` | `https://{slug}.pinpointhq.com/postings.json` (documented by Pinpoint): the whole board in one request, with description, `workplace_type` and compensation |
| `sources/oracle_ce.py` | Oracle HCM Candidate Experience: the JSON the site itself calls (`recruitingCEJobRequisitions`, pages of 25) + detail per posting (`recruitingCEJobRequisitionDetails`) only for new postings or postings whose list fields changed (cache in `site_pages`, cap `--oracle-details` per run). Board `oracle_ce:{host}/{site}`, name with `--board ... --name`. 2 s between requests, only `*.oraclecloud.com` hosts. Terms evidence in `policy.py` |
| `sources/solides.py` | Solides (Brazil): `apigw.solides.com.br/jobs/v3/companies/{slug}/vacancies?take=25&page=N` (what the company's careers page reads); public posting at `{slug}.vagas.solides.com.br/vaga/{id}` |
| `sources/bamboohr.py` | `https://{slug}.bamboohr.com/careers/list` + `/careers/{id}/detail` (up to 60 details per board, always the first ones). `link_only` |
| `sources/hiringroom.py` | HiringRoom (Argentina): HTML of `{slug}.hiringroom.com/jobs` (20 per page; the following pages with the same POST the page makes) + detail for the description (only for classification). `link_only` |
| `agency_report.py` | Report (excludes nothing): boards with agency language ("our client is", "for one of our clients", "nuestro cliente", "nosso cliente", "on behalf of a client") or repeated titles. Read only |
| `sources/sitemap.py`, `jsonld.py` | Streaming sitemap reader and schema.org `JobPosting` reader |
| `sources/common.py` | Builds the common Job, calls the classifier; `Batch` (list with `complete`) and `safe_xml` |
| `classify.py` | Rule-based eligibility: location strings + title + description; `eligible_for(job, pais)` for queries |
| `geo.py` | Dictionary of countries (ISO-2), regions, US states, Canadian provinces and cities |
| `policy.py` | `SOURCE_POLICY`: per source, distribution mode (`full` or `link_only`), label, attribution, rate limit, date precision and `ai_train` |
| `net.py` | HTTP client with per-host rate limit, robots.txt, `Content-Signal` and retries |
| `db.py` | SQLite schema (`jobs`, `job_sources`, `companies`, `crawl_runs`, `feeds`, view `jobs_v`), upsert with dedupe and migration, sweep of old postings, exclusions; `python db.py slim` |
| `companies.py` | Discovers companies from the YC list and guesses the slug (Ashby, Greenhouse, Lever, Personio, Teamtailor, Recruitee); Workday seeds |
| `crawl.py` | CLI: discover, fetch boards, upsert, close postings that are gone. `--due`: scheduled parallel run (one thread per ATS host) by tiers; closing rules; record in `crawl_runs` |
| `discover.py` | Discovery at scale: reads the Common Crawl URL index (raw files on data.commoncrawl.org), extracts the slug of each Greenhouse, Lever, Ashby, Workable, Recruitee, Teamtailor, Personio and Workday board, stores it in `discovery_candidates` and confirms it with one GET per board (and fetches it if it exists) |
| `reclassify.py` | Reclassifies already stored rows without network (location, title, description) and repairs mojibake; `--dry-run` only reports. Copies the database to `data/jobs.pre-reclassify-<hora>.db` before writing |
| `display_names.py` | Display name of the company: brand of each Workday tenant (`WORKDAY_NAMES`, verified), real name if it exists (YC, board, JSON-LD), otherwise the readable slug ("acme-labs" to "Acme Labs"). Used by `build_job` on every fetch |
| `names.py` | Fixes `company_name` (and the company part of `dedupe_key`) of already stored postings; idempotent. `--fetch-names N` first reads the name of Ashby/Lever boards that have none. Copies the database to `data/jobs.pre-names-<hora>.db` before writing |
| `stats.py` | Counts by source, work mode, scope, countries, regions, date precision, freshness, failures and `needs_review` |

## Usage

Everything is run from this folder (`radar/engine`). The default database is `data/jobs.db`. Several `crawl.py` can run at once on the same database if each one hits different hosts (WAL + `busy_timeout`).

```
python -m pytest -q tests                             # tests without network (fixtures in tests/fixtures)
python crawl.py --due --max-minutes 12                # scheduled run (the one the timer runs every 15 min)
python crawl.py --feed workable                       # Workable feed now (never twice within an hour)
python crawl.py --exclude lever:x --reason "agregador: ..."   # exclude a board with its evidence
python db.py slim --db data/jobs.db                   # reduced copy in data/jobs.slim.db (the original is untouched)
python crawl.py --discover 150                        # 150 new YC companies on Ashby/Greenhouse/Lever
python crawl.py --discover 150 --ats personio,teamtailor,recruitee --europe-first
python crawl.py --workday-seeds 30 --details 15       # Workday sites from companies.WORKDAY_SEEDS
python crawl.py --jazzhr 80 --jazzhr-feed 3 --details 10
python crawl.py --join 150 --details 5
python crawl.py --dover-census                        # only counts Dover companies and postings
python crawl.py --recrawl --only ashby,greenhouse     # re-fetches boards already found
python crawl.py --board workday:nvidia.wd5/NVIDIAExternalCareerSite --board recruitee:bunq
python discover.py harvest --ats greenhouse,lever,ashby --crawl CC-MAIN-2026-47   # candidates from Common Crawl
python discover.py probe --ats greenhouse,lever,ashby --limit 3000 --max-minutes 120
python discover.py status                             # candidates per ATS and how many are left to probe
python discover.py harvest --ats pinpoint,bamboohr,hiringroom,solides             # ATSs added on 2026-12-03
python discover.py probe --ats solides,hiringroom,pinpoint,bamboohr --limit 300 --max-minutes 15
python agency_report.py --min-jobs 10 --top 40          # possible agencies to review by hand
python stats.py                                       # summary of open postings
python stats.py --all --top 20
```

Useful `crawl.py` options: `--due`, `--no-feed`, `--subdomain-workers N` (threads per subdomain ATS, 1 by default), `--verify N` (unseen postings checked one by one on a partial board, 25 by default), `--db ruta`, `--remote-first`, `--europe-first`, `--workable-details N` (25 by default), `--details N` (details per board on Workday, JazzHR and JOIN, 15 by default; each detail is one request), `--max-minutes N` (does not start new boards after that time), `--join-skip N`.

## How companies are found

| Source | Discovery |
|---|---|
| Ashby, Greenhouse, Lever, Workable | YC list + slug guess |
| Personio, Teamtailor, Recruitee | YC list (European ones first with `--europe-first`) + slug guess. They have no global customer sitemap |
| Workday | Seed list in `companies.WORKDAY_SEEDS`, each confirmed with a probe. There is no global sitemap and the tenant (`wdN` + site) cannot be guessed |
| JazzHR | Public sitemap `app.jazz.co/feeds/google/xml/0..4` (declared in the robots of each applytojob host). No guessing |
| JOIN | Sitemap `join.com/companies/sitemap.xml`. No guessing |
| Dover | Sitemap `jobs.dover.com/feed/jobs_sitemap`. Census only |
| Pinpoint, BambooHR, HiringRoom, Solides | `discover.py` (Common Crawl, one subdomain per company). Candidates on 2026-12-03: Pinpoint 371, BambooHR 3,529, HiringRoom 139, Solides 551 (crawls CC-MAIN-2026-47, 2026-30, 2026-08, 2025-47) |
| All of the above except JazzHR, JOIN and Dover | `discover.py`: Common Crawl URL index (see below) |

### Common Crawl (`discover.py`)

- Common Crawl is a free public archive of the web; its terms allow reusing the data. Its URL index lists every page it captured on the ATS hosts, and the board slug is in the URL (`boards.greenhouse.io/{slug}`, `jobs.lever.co/{slug}`, `{slug}.recruitee.com`, `{tenant}.wdN.myworkdayjobs.com/{locale}/{sitio}`).
- The index server (`index.commoncrawl.org`) answers 504 to these queries, so the raw files are read instead: `cluster.idx` (about 100 MB, sorted by SURT key) is binary-searched with 64 KB `Range` reads, and from the `cdx-*.gz` files only the blocks (about 250 KB compressed) that cross from one board to another are downloaded. A block whose first key and the next block's first key belong to the same board is not downloaded. A harvest of Greenhouse + Lever + Ashby from one crawl is a few dozen requests.
- The robots of `index.commoncrawl.org` and `data.commoncrawl.org` say `Disallow: /` with the comment "this disallow is for crawlers. of course you are welcome to download our data via https". So those files are read without a robots check, at 1 request per second. Every request to an ATS still goes through `net.Client` (robots, 1 per second per host).
- Candidates go to the `discovery_candidates` table (`ats`, `slug`, `origin`, `hits` = captures seen, used for ordering). The probe result goes to `companies` like any other discovery, and a slug already in `companies` (case-insensitive) is not probed again. Slugs are stored in lowercase: Lever only accepts lowercase and Ashby, Greenhouse and Workday accept either (verified on 2026-12-03).
- Ashby and Lever: the board GET is the probe, so a found board costs no extra request. Greenhouse: the probe returns the board name (`board_name`) and the board is then fetched with `content=true`.
- `probe` runs one thread per ATS (each ATS is a different host, and each thread has its own client and its own sqlite connection); there is never more than one request per second to the same host.
- The list from `github.com/Riley-Dorrington/job-board-aggregator` (`data/*_companies.json`, about 28,000 slugs) was discarded: the code is MIT but the data is CC BY-NC 4.0 (commercial use requires permission). It comes from the same method (Common Crawl), which can be repeated without that restriction.

### Resuming discovery

`probe` always takes the remaining candidates, from highest to lowest `hits`; it can be stopped and run again without repeating anything:

```
python discover.py status
python discover.py probe --ats greenhouse,lever,ashby --limit 5000 --max-minutes 120
python discover.py probe --ats workable,recruitee,teamtailor,personio --limit 2000 --max-minutes 60
python discover.py probe --ats workday --limit 500 --details 5 --max-minutes 60
python discover.py harvest --crawl CC-MAIN-2026-30 --ats greenhouse,lever,ashby   # older crawls add slugs
```

## Schema

### `jobs` (one row per posting, after dedupe)

`id` (`fuente:slug:job_id` of the first source that saw it), `source`, `company_slug`, `company_name`, `title`, `department`, `employment_type`, `url`, `apply_url`, `posted_at`, `updated_at` (ISO UTC), `posted_precision` (exact, approx, unknown), `workplace` (remote, hybrid, onsite, unknown), `location_raw`, `description_text` (plain text, at most 4,000 characters stored; the classifier reads up to 20,000), `salary_min`, `salary_max`, `salary_currency`, `salary_period` (year, month, hour; if the period is unknown the amount is not stored), `eligibility_scope` (global, countries, regions, unknown), `eligibility_countries` (JSON ISO-2), `eligibility_regions` (JSON: LATAM, EU, NA, EMEA, APAC, AMER, MENA, AFRICA), `timezones`, `evidence` (exact quotes separated by ` || `), `needs_review`, `distribution`, `source_label`, `canonical_url`, `dedupe_key` (normalized company, normalized title, scope), `first_seen`, `last_seen`, `is_open`.

### `job_sources` (one row per source that lists the posting)

`source_id` (`fuente:slug:job_id` as reported by that source), `job_id` (the `jobs` row it belongs to), `source`, `company_slug`, `url`, `first_seen`, `last_seen`, `is_open`.

### `companies` (one board per row)

The usual columns (`ats`, `slug`, `status`, `checked_at`, `http_status`, `yc_slug`, `name`, `board_name`, `website`, `jobs_count`, `last_crawled_at`, `crawl_status`) and the ones for the tiered crawl:

- `status`: `found` (fetched), `not_found`, `blocked`, `error`, `census` (Dover), `feed` (company that only arrives through the Workable feed), `gone` (disappeared: 404 twice), `excluded` (aggregator, never fetched). A new probe cannot take a board out of `excluded`.
- `status_reason`: why it is `gone` or `excluded` (with the evidence).
- `tier` (`hot`, `warm`, `quiet`), `next_due_at`, `first_crawled_at`, `last_new_at` (last fetch that brought a new posting), `last_ok_at`, `gone_first_at` (first 404 of the current streak).
- Index `companies_due (status, next_due_at)`.
- `kind`: NULL = employer, `recruiter` = publishes postings for other companies (the site says so: "Publicada por una reclutadora" (Posted by a recruiter); it is not excluded for that). `config`: per-board JSON for sources that need more than a slug (jsonld).

### `crawl_runs` (one row per run, for the dashboard)

`started_at`, `finished_at`, `mode`, `boards_due`, `boards_crawled`, `boards_failed`, `jobs_seen`, `jobs_new`, `closed_missing`, `closed_verified`, `closed_gone`, `closed_stale`, `closed_excluded`, `boards_gone`, `feed_jobs`, `requests`, `duration_s`, `notes` (JSON with the same counts per thread/ATS).

### `feeds`

`name` (`workable`), `last_run_at`, `last_status` (`running`, `ok`, `partial`, `error N`), `jobs_seen`, `next_due_at`.

### View `jobs_v`

`jobs` + `hours_since_posted` (now minus `posted_at`, computed at query time), `found_after_hours` (`first_seen` minus `posted_at`), `new_since_first_crawl` (1 if the posting appeared after the first fetch of its board), `n_sources` and `stale` (1 if `last_seen` is more than 72 h old).

### For the site: which postings to show

Show only `is_open = 1 AND last_seen >= :corte`, with `:corte = db.visible_cutoff()` (now minus 72 h, in the same ISO format `YYYY-MM-DDTHH:MM:SSZ`). It uses the index `jobs_last_seen (last_seen)` (do not create an `(is_open, last_seen)` index: SQLite picks it for any `is_open=1` and lookups by url or dedupe end up scanning every open posting). In `jobs_v` the same thing is `is_open = 1 AND stale = 0` (no index: the direct filter on `jobs` is better). Never compare against SQLite's `datetime('now')`: it uses a space instead of `T` and the text comparison fails. "Verificada hace X h" (Verified X h ago) = now minus `last_seen`.

## Freshness

- `first_seen` is set the first time any source shows the posting and never moves. `last_seen` is updated on every fetch.
- `posted_precision` says how much to trust `posted_at`: `exact` (ATS timestamp: Ashby, Greenhouse, Lever, Workable, Personio, Teamtailor, Recruitee, JOIN), `approx` (day only, or relative like "Posted 3 Days Ago": Workday, JazzHR), `unknown` (no date: JazzHR without detail).
- "La encontramos X horas despues de publicada" (We found it X hours after it was posted) = `found_after_hours` with `posted_precision='exact'` and `new_since_first_crawl=1`. Postings that were already in a board's first fetch do not count: they already existed when we arrived. This figure only makes sense after several periodic fetches.

## Dedupe

- When a posting arrives from a new source, an open posting from ANOTHER source with the same `canonical_url` or the same `dedupe_key` is looked up. If it exists, no new row is created in `jobs`: a row is added to `job_sources` with that source's url.
- Within a single source nothing is merged (a board can have two openings with the same title).
- A posting is closed only when every source that listed it has stopped showing it.
- An old database migrates itself when opened: `posted_precision` is added and each posting gets its row in `job_sources`.

## Closing postings (never show dead postings)

All times are stored as `YYYY-MM-DDTHH:MM:SSZ` and cutoffs are computed in Python in that same format.

| Rule | Exact threshold | Where |
|---|---|---|
| Missing from a complete fetch of its board | closed in that run | `db.close_missing` |
| Partial board (Workday with more than 2000 postings, a page that failed) | nothing is closed from the list; up to 25 unseen postings are checked one by one (oldest first): 404/410 closes it, open renews its `last_seen`, any other response changes nothing. Only Workday has `check_job` | `crawl.verify_unseen` |
| Board that disappears | 404 or 410 on two fetches, the second 20 h or more after the first of the streak: all its postings are closed and the board moves to `status='gone'`. 429, 5xx, network errors and robots never count; they do not break the streak either. Only a successful fetch resets it | `crawl.record_failure` |
| Not seen | more than 72 h: hidden (not closed) | `jobs_v.stale`, `db.visible_cutoff()` |
| Not seen | more than 14 days: `is_open=0` (source and posting), in the sweep at the end of each run | `db.sweep_stale` |
| Excluded board (aggregator) | its postings are closed on connect; it is never fetched again | `policy.EXCLUDED_BOARDS`, `db.apply_exclusions` |

A posting that reappears is reopened (`is_open=1`). A posting seen by several sources is closed only when all of them have stopped listing it.

Workday: the listing is now requested in full up to Workday's cap of 2000 (previously 400), so almost all its boards are complete. Those over 2000 stay partial: one-by-one verification and, for the rest, the 14-day rule. There is no documented way to split the Workday search without guessing facets per tenant.

Listing-only fetch (the detail budget ran out): if the posting already had a description, the description and the fields derived from it (eligibility, salary, quote, `posted_at`) are kept; only `last_seen` and what the listing provides are renewed.

## Tiered crawl (`--due`)

- The timer runs `crawl.py --due --max-minutes 12` every 15 minutes. Each run takes the `found` boards whose `next_due_at` has passed, most overdue first (never-scheduled ones before that), and does not start new boards after 12 minutes.
- Tiers (`crawl.tier_for`): `hot` every 1 h if it had a new posting in the last 7 days or lists more than 100 postings; `quiet` every 24 h if we have tracked it for 30 days or more and it had no new postings in 30 days; `warm` every 6 h for the rest (and any board with no history). On a board's first fetch every posting is "new", so that one does not count.
- After an error: 429, 5xx or network retries in 1 h; robots in 24 h; the first 404/410 in 20 h (for the second "disappeared" check).
- Parallel: one thread per single-host ATS (Ashby, Greenhouse, Lever, Workable, JOIN) and one per subdomain ATS (Personio, Teamtailor, Recruitee, JazzHR, Workday; `--subdomain-workers N` splits by host). Each thread has its own `net.Client` and its own SQLite connection (WAL, `busy_timeout` 60 s, short transactions). This way there is never more than 1 request per second to the same host (Workable 4 s), and robots is checked on every run.
- Unchanged postings: a hash of each raw posting is stored (`job_sources.raw_hash`). If it arrives identical on the next fetch, only `last_seen` is renewed (it is not normalized or classified again). This cuts CPU per run a lot. A classifier change does not reclassify those rows by itself: that is what `reclassify.py` is for.
- Writing: batches of 200 postings per transaction (SQLite's write lock is held briefly) and up to 3 retries if another thread holds it. With whole-board transactions, a thread holding the lock was starved of the GIL by the other CPU-busy threads and the rest exceeded the 60 s `busy_timeout` ("database is locked").
- Each run leaves its row in `crawl_runs`.

## Workable global feed

- `https://www.workable.com/boards/workable.xml`: Workable documents it for job boards it has no integration with (help.workable.com, article 4420464031767): the whole file must be read and filtered on our side, at most one request per hour, with `Accept-Encoding: gzip` (without it, it answers 403) and without altering the posting URLs. The robots of www.workable.com allow it (`Content-Signal: search=yes, ai-input=yes, ai-train=no`). The terms at www.workable.com/terms are for customers and do not address this.
- The compressed file is first downloaded to an anonymous temporary file (1 MB at a time, memory does not grow) and then parsed from disk as a stream (gzip + `xml.etree.iterparse`, each `<job>` is deleted after use), in batches of 500 per transaction. Parsing while downloading was too slow: on 2026-12-03 the server cut the connection after 2 minutes (20,071 postings). A `<!DOCTYPE`/`<!ENTITY>` is rejected.
- A cut download or broken XML stores what arrived but closes nothing (`feeds.last_status='partial'`).
- Postings from boards we already fetch directly (`status` `found`, `gone` or `excluded`) are skipped: their board handles them. The rest are stored as `workable:{empresa-normalizada}:{shortcode}` and the company in `companies` with `status='feed'`.
- Closing: only if the file was read completely (up to `</source>`) and brought at least half the postings of the previous run; then postings from `feed` companies that did not come are closed. A cut file closes nothing.
- The attempt is recorded in `feeds` before the request, so neither an error nor `--feed workable` repeats the request within the hour.

## Distribution and data use (per-source policy)

- `full`: the company's own board (all the ATSs above). Title, location, salary and description are stored and can be shown.
- `link_only`: third-party job boards with restrictive terms (Get on Board, Remotive, LinkedIn later). Only title, company, `location_raw`, eligibility, short quote (200 characters), original url and `source_label`. `description_text` stays empty and the salary is discarded. Applied by `policy.apply_policy` in a single place. `link_only` fetchers: BambooHR and HiringRoom (the description is read only for classification and is not stored; since it is not stored, their details always go to the same postings, so eligibility does not change from one run to the next).
- Teamtailor, Lever and Workable send `Content-Signal: ... ai-train=no`: indexed and shown, never used to train models (`ai_train: "no"` in `SOURCE_POLICY`). We do not train models on posting text; the field is only a record.
- Descriptions: the classifier reads the full text (up to 20,000 characters) and then only up to 4,000 is stored (`sources/common.STORE_DESC_CAP`). The site shows at most 600.

## Exclusions (not employers)

`policy.EXCLUDED_BOARDS` lists boards that republish other companies' postings. They stay `status='excluded'` with the evidence in `status_reason`, are never fetched and their postings are closed. One is added only with evidence.

| Board | Evidence |
|---|---|
| `lever:jobgether` | 4,700 of 4,799 postings say "This position is listed on behalf of a partner company" |
| `workable:uptalent-io` | Staffing marketplace: 272 of 661 postings with client/staffing language ("Our client, a US-based engineering company ...") |
| `lever:bluelightconsulting` | Staff augmentation: 14 titles published 1,036 times (about 74 copies of each, one per city/country) |
| `recruitee:altiussearchgroup` | Search firm: 54 of 67 ("searching for an Account Executive for one of our clients") |
| `ashby:onhires` | Agency: "We're hiring for our client, a fast-growing B2B growth agency ..." (24 of 40) |
| `ashby:pragmatike` | Agency: "on behalf of" / "Our client is ..." (56 of 63) |
| `ashby:multiplymii` | Remote staffing: "Our client is ..." with different clients (43 of 46) |
| `lever:aogarciaagency` | 3,161 near-identical work-from-home insurance sales ads (156 titles, about 21 copies of each) |
| `recruitee:eworgmbh` | Not jobs: 500 "Co-Founder (100 % remote)" calls from a founders program |
| `recruitee:tgs`, `recruitee:transperfect4` | Duplicates of `recruitee:transperfect` (the same 803 postings); `transperfect` is kept |

Reviewed and NOT excluded: `greenhouse:agency` (Meridial): hires freelancers for AI training projects it runs for its clients; it is the employer of the work, it does not republish other companies' postings. TransPerfect (`recruitee:transperfect`): a real translation company, "our clients" are its clients.

To find new ones: `python agency_report.py` (read only). Lists boards with more than 25% of postings containing strong agency phrases ("our client is", "for one of our clients", "hiring for our client", "on behalf of a client", "nuestro cliente busca", "para un cliente", "nosso cliente") or with 3 or more postings per distinct title. It does not count "staffing", "headhunter" or "Talent Partner": they appear mostly in the employer's own legal notices ("we do not accept agency CVs") and in the internal recruiter's job title. Candidates that came up on 2026-12-03 (not excluded, to review): `ashby:themuralgroup`, `ashby:lavendo`, `workable:avomind`, `workable:catilas-resources-limited`, `workable:apply2day`, `workable:total-resourcing-ltd`, `teamtailor:trevorfrances`, `recruitee:resourcefultalentgroup`, `recruitee:themortgagetalentnetwork`, `greenhouse:sustainabletalent`, `workable:cross-border-talents`, `workable:speakit`, `workable:rockstar`, `ashby:the-rec-hub`, `ashby:designworkstalent`, `ashby:latamcent`; and by repeated titles `workable:america-s-pharmacy-group-llc` (308 postings, 1 title), `greenhouse:n2publishingglassdoor` (242, 1), `jazzhr:proautomated` (114, 1), `workable:top-shelf-trivia` (258, 3).
- JOIN: the posting's contact person is not stored.

## New sources (2026-12-03): evidence

Each new source meets: public data meant to be consumed (documented public JSON or the company's own careers page), robots allows it, the terms do not prohibit it and there is no login. Reviewed on 2026-12-03.

| Source | Data | robots | Terms | Mode |
|---|---|---|---|---|
| Pinpoint | `postings.json`, documented: https://developers.pinpointhq.com/docs/jobs-json-endpoint ("can be fetched client side", no key) | `{slug}.pinpointhq.com/robots.txt`: only `Disallow: /mydata, /admin, /companies` | https://www.pinpointhq.com/legal : contract with customers, no clause on automated reading | full |
| Solides | JSON read by the company's careers page (`apigw.solides.com.br/jobs/v3/...`) | `{slug}.vagas.solides.com.br/robots.txt` 404, `apigw.solides.com.br/robots.txt` 403 (no restriction, RFC 9309); `vagas.solides.com.br` allows `/` to `*` | https://solides.com.br/termos-de-uso/ : contract with customer companies (3.3 forbids the customer from copying text from the software); nothing for visitors. Solides also offers a job-openings MCP for candidates (https://solides.com.br/lp/mcp-solides-vagas/) | full |
| BambooHR | The tenant's `/careers/list` and `/careers/{id}/detail`, the ones its careers page uses | tenant: `User-Agent: * / Disallow:` (everything allowed) | https://www.bamboohr.com/legal/terms-of-service 4.2: forbids CUSTOMERS from copying Service content with robots. We are not customers, but out of caution `link_only` | link_only |
| HiringRoom | HTML of `{slug}.hiringroom.com/jobs` and of each opening (no JSON-LD) | tenant 404 (no restriction); `hiringroom.com`: `Allow: /`, only `Disallow` of `/demo/api-next/` and `/home/api-next/` | https://hiringroom.com/hiringroom/terminos_y_condiciones : "reproduccion y/o comercializacion no autorizada del Contenido" (unauthorized reproduction and/or commercialization of the Content) is illegal. Hence `link_only` (we do not store the text) | link_only |

First local run (2026-12-03, `discover.py probe` 10 min + paginated HiringRoom): Pinpoint 39 boards / 3,623 postings (46 eligible for Peru), Solides 228 / 2,450 (9), BambooHR 83 / 1,137 (0), HiringRoom 71 / 1,128 (85). Candidates still unprobed (BambooHR about 3,400, Pinpoint about 330, Solides about 225): `python discover.py probe --ats bamboohr,pinpoint,solides --limit 4000`.

Evaluated and NOT implemented:

| Source | Why |
|---|---|
| Gupy (Brazil, the largest in LATAM) | Data and robots yes: `{slug}.gupy.io` has every opening in `__NEXT_DATA__` and robots only forbids `/companies` and `/candidates`. But the terms (https://www.gupy.io/termos-de-uso-recrutamento-e-selecao-candidatos, which also apply to "Usuarios em geral") forbid "agregar, copiar ou duplicar partes do Gupy ..., incluindo oportunidades de trabalho". Path: ask Gupy for permission or for a job-distribution integration |
| Breezy HR | `{slug}.breezy.hr/json` works and robots allows it, but the terms (https://breezy.hr/terms, section 5) forbid "access or search the Service by any means other than our publicly supported interfaces (for example, scraping)" and `/json` is not documented |
| Rippling | `ats.rippling.com/api/v2/board/{slug}/jobs` works and robots only forbids `/internal/`. Terms not verified: https://app.rippling.com/legal/user does not load without JavaScript. Must be read before implementing |
| Buk | robots `User-agent: * Disallow: /` (only allows named bots) |
| Factorial | robots `Disallow: /` on `api.factorialhr.com` and on the `*.factorialhr.com` tenants |
| iCIMS | 2,746 hosts in Common Crawl; robots allows `/jobs/*` and publishes a sitemap; each posting has JSON-LD, but it costs one request per posting. Terms not reviewed. Next candidate (GitHub uses iCIMS) |
| Jobvite, Comeet, Homerun | Low volume in Common Crawl (Homerun 48 hosts) or terms not reviewed; not implemented |

## Company career sites with schema.org JobPosting (source `jsonld`, 2026-12-04)

`sources/jsonld_site.py` reads the career site of a company (or recruiter) that publishes `JobPosting` in JSON-LD. One board per host (`jsonld:niuro.io`); its configuration goes in `companies.config` and it is added by hand, after reading the site's robots.txt:

```
python crawl.py --add-jsonld https://niuro.io/jobs/ --jobs-sitemap https://niuro.io/sitemap-jobs.xml --recruiter
```

- Posting URLs: from the sitemap (or a sitemap index on the same host); if there is none, from the listing page (its `ItemList`, or its links under the listing path), or the `JobPosting` entries embedded in the listing. `--job-pattern` (regex on the path) is optional; without it, the URL that is a prefix of the others (the `/jobs/` index page) is discarded.
- Each page is fetched once and its JobPosting is kept in `site_pages`; it is fetched again only if it is new, if its `<lastmod>` changed, if it failed last time, or (without lastmod) every 72 h. Cap of 200 pages per run, new ones first. 2 s between requests to the site, robots on each host, our User-Agent.
- Closing: the listing is complete, so a posting that leaves the sitemap is closed immediately; also a 404/410 page, one without JobPosting or with an expired `validThrough`. An empty sitemap or a failing child sitemap closes nothing.
- Nothing is ever fetched from Indeed, LinkedIn, Computrabajo, Bumeran, Get on Board, Gupy, Breezy, Buk or Factorial (`BLOCKED_DOMAINS`), nor URLs on a host other than the board's.
- Mapping: `title`, `description` (text, 4,000 characters stored, the site shows 600), `datePosted` (exact; approx if it is only a day), `validThrough`, `employmentType`, `hiringOrganization.name`, `jobLocation`, `jobLocationType` TELECOMMUTE = remote, `applicantLocationRequirements` (names or ISO codes; on a remote posting these are the countries that can apply and the office address is not classified), `baseSalary`; `apply_url` = the page's "Apply/Postular" link.

Niuro (niuro.io), first run 2026-12-04: robots allows `*` except `/cdn-cgi/` (Content-Signal search=yes, ai-train=no, use=reference). 45 URLs in the sitemap, 11 with JobPosting (all 11 remote for 18 LATAM countries); the other 34 pages are real postings without structured data (for example on-site in Santa Clara) and are not stored. Niuro recruits for third parties: `kind='recruiter'`.

Microdata (SAP SuccessFactors Career Site Builder): if a page has no `JobPosting` in JSON-LD, `sources/microdata.py` reads `itemscope`/`itemtype`/`itemprop` (stdlib HTMLParser) and returns the same dict, so `jsonld_site` works for both. Antamina (mastalento.antamina.com), first run 2026-12-04: robots only forbids `/applybutton/`, `/talentcommunity/`, `/services/`, `/preapply/` and similar; `/sitemap.xml` lists the 6 postings, all 6 in Peru and in Spanish. Added with `--jobs-sitemap https://mastalento.antamina.com/sitemap.xml --job-pattern '^/job/'`.

SuccessFactors location quirks (2026-12-05, from 30+ LATAM CSB sites): a `streetAddress` of the form "Tumbes, PE" (also "Callao, PE, 07001" with a postal code, or a bare "NI") is read as city + ISO-2 country; a code that is also a US state or Canadian province ("Barranquilla, CO", "Neuquen, AR") counts as the country only when the page is in Spanish or Portuguese (`<html lang>`, kept in the raw posting as `lang`). Next to a country, an `addressRegion` of 4 letters or less is dropped (CSB truncates regions: "Bogota, DC, Colombia" was read as Washington DC, "Perth, WA, Australia" as Washington state), and a written-out `addressCountry` ("Colombia") is also passed as a country hint. A page without `itemprop="title"` takes its `og:title`; a repeated `itemprop="description"` is joined.

URLs: `net.Client` sends every URL encoded (`net.safe_url`: path and query in UTF-8 with %, host in IDNA, idempotent if already encoded); robots.txt rules are compared against that encoded path.

## Robots and skipped sources

- SmartRecruiters: `api.smartrecruiters.com` has `User-agent: * Disallow: /`. There is no module.
- Dover: robots allows the sitemaps and the posting pages, but the pages are a JavaScript shell with no data (no JSON-LD) and the data lives in `/api/`, which robots forbids (also `/.well-known/`). Only the census is stored in `companies` (`status='census'`, `jobs_count`).
- JOIN: the sitemap `sitemap-jobs-index.xml` answers 403; the companies one is used.
- The robots parser understands wildcards: previously join.com's `Disallow: /*/lp/` was read as `Disallow: /`.

## Eligibility rules (summary)

- "North America", "NAMER": US + CA (MX only if the text says so). Does not include LATAM.
- "Remote (US)", "Remote - USA", "US Only": US only.
- "Americas", "AMER": stored as region AMER with `needs_review=1`, never as LATAM or as a country list. Only if the description names countries are those countries stored.
- "LATAM" without countries: region LATAM. "LATAM (Brasil, Mexico)": those countries.
- "must reside in X", "authorized to work in X", "debe residir en X": restricts to X.
- "worldwide", "anywhere in the world", "Remote, Global": global, but in the description it only counts if the phrase is about the candidate or the role ("you can work from anywhere", "we hire anywhere", "open to candidates anywhere"). If the subject is the company, its customers or businesses ("powering businesses all over the world", "start a business from anywhere") it does not count.
- Placeholder locations (`N/A`, `na`, `LOCATION`, `TBD`, empty) are ignored; with no other clue it stays `unknown` and `needs_review`.
- "Remote" alone: the description is read; if it says nothing, `unknown` and `needs_review`.
- Title: a word in the title describes the scope of the role, not who can apply. The title never makes a posting global or regional ("Global Portfolio Manager", "Sr. Director, Americas Partner Sales", "Sr Manager, LATAM Controller", "... - EMEA Remote" stay without scope). It only contributes a COUNTRY when a piece of the title is nothing but a place: "(Remote, Peru)", "- Lima", ", UK", "Syracuse, NY". "Account Manager India" does not count. If the title is the only source, `needs_review=1`; the description or the ATS country confirms it. On remote postings, a country in the title overrides the office city (also with `needs_review`).
- Ashby: `workplaceType` is used, never `isRemote` (wrong in 68% of cases).
- Workable: if all locations are `hidden`, the country is only an anchor; the country from the title or the description is used, and if that is not enough it stays `needs_review`.
- If the location string and the description disagree, the string is kept, both quotes are stored and it is marked `needs_review`.
- Queries: `classify.eligible_for(job, "PE")`, on the stored fields (never rereads `evidence`, which may be the title). Without `needs_review`: global, the listed country, or a stored region that contains it (LATAM, EU, NA, EMEA, MENA, AFRICA, APAC; `geo.QUERY_REGION_MEMBERS`). With `needs_review=1`: only the listed country or LATAM, EU, NA. AMER never qualifies. The `pais` filter in `radar/web/queries.py` is the same rule in SQL.
- Charset: text is decoded with the response charset (UTF-8 if none is declared; a valid UTF-8 body labeled latin-1 is read as UTF-8) and JSON always as UTF-8. `build_job` repairs mojibake ("Ã©" to "é"), so a new fetch fixes the row.

## Skills, job titles and seniority (`skillmatch.py`, `skills_pass.py`)

No AI: dictionary + rules, deterministic and explainable. The same algorithm will be ported 1:1 to the browser (phase 2, the CV is read on the client and never uploaded), which is why everything is data in three JSON files:

| File | What it is |
|---|---|
| `skills/skills.json` | 624 skills (id, category, es/en label, ESCO id if any, `broad`, `implies`), ~7,000 phrases in en/es/pt/de/fr/nl with their rules and 230 paraphrase patterns |
| `skills/titles.json` | ~80 job title families with ~4,000 phrases (includes ESCO forms) |
| `skills/rules.json` | context groups, seniority words, years-of-experience patterns, section headings, guards |
| `skills/curated_*.txt` | hand-written source (one line per skill: `id\|cat\|es\|en\|terminos\|pista ESCO`) |
| `skills/curated_para.txt` | verb + object paraphrase patterns (`id \| manag*/own ~3 key/strategic accounts`) |
| `skills/curated_meta.txt` | metadata for phase 2 matching: `broad` (generic skill, weighs less) and `implies` (postgresql -> sql, react -> javascript, pytorch -> machine_learning) |
| `skills/esco_labels.json`, `skills/fetch_esco.py` | multilingual ESCO labels used (public API, no account) |
| `skills/build.py` | compiles curated + ESCO into `skills.json` / `titles.json` with a version hash |

Algorithm (exact detail in the `skillmatch.py` docstring): tokens from the original text (`node.js`, `c++`, `.net`, `r&d` stay whole; elisions like `l'anglais` are split), accent folding, longest-phrase lookup in a trie (with `-s`/`-es` plural), and per-term rules: exact case (`=Go`, `=R`, `=Swift`), vetoes by previous/next word, and context (for example `Go` only near another language or programming words; `Excel` not in "excel at"; `English` only near "fluent", "nivel", "C1"). Paraphrase layer (step 5b): precise verb + object patterns in en/es/pt/de/fr ("manage/grow key accounts", "gerir a carteira de clientes", "build dashboards", "write SQL queries", "on-call rotation", "ship features in React"), with gaps of 0 to 3 tokens that never cross a period, colon or line break; each pattern was kept only if it added more hits than errors on the tuning sets. `technical_support` no longer comes from any "troubleshoot": it requires "technical support / soporte tecnico" or "troubleshooting" near support words (group `techsupport`: support, tickets, helpdesk, Zendesk...). Global guards: team or company names ("Product Management team", "equipo de reclutamiento", "... Solutions"), fields of study ("degree in Nursing", "... or a related field"). Sections: requirements / nice-to-have / duties / company-benefits / education; anything that only appears in the company or benefits block is discarded. Seniority from title words (or from years: 0-1 junior, 2-4 mid, 5+ senior) and `years_min` from phrases like "N+ years / N anos de experiencia".

    python skills/build.py                      # recompiles the JSON after editing curated_*.txt or rules.json
    python skills_pass.py --db data/jobs.db     # incremental (text fingerprint + taxonomy version)
    python tests/skills_eval/eval_skills.py --split heldout [--adjudicated] [--errors]

Table `job_skills(job_id, skills, required, nice, titles, seniority, years_min, checked_at, text_fp)`. `crawl.py` runs `quality.run` and then `skills_pass.run` at the end of each run, with the same connection and a `--post-minutes` cap (4 by default; `--no-post` skips them). A full pass cut by the cap resumes where it stopped (`skills_meta.all_cursor`). Speed: ~6 ms per posting locally with the paraphrase layer (~25 min for 263k postings the first time after a taxonomy change, spread over several runs by the cap; afterwards only new or changed ones).

Precision (evaluation with hand labels, see `tests/skills_eval/`; taxonomy v2 of 2026-12-03): the new held-out set `heldout2` (60 postings: 25 en, 15 es, 8 pt, 6 de, 6 fr, 11 families, fixed-seed sample, labeled blind and evaluated only once) gives precision 0.80 and recall 0.73 raw; 0.84 / 0.75 with blind adjudication of disagreements. English 0.81 / 0.77, Spanish 0.88 / 0.79, German 0.94 / 0.78, French 0.78 / 0.76, Portuguese 0.88 / 0.61 (adjudicated). The previous taxonomy on the same 60 postings: 0.82 / 0.69 raw. The target (0.90 / 0.75 on en and es) is met for recall but not for precision: `tests/test_skills_eval.py` marks it as an expected failure on `heldout2` and guards the current levels of all sets against regressions. The previous `heldout` had already been looked at in reports and is now one more tuning set (with `dev3`, `dev4`, `dev5`, each measured blind before tuning). Speed after v2: ~6 ms per posting.

Source and license: ESCO (European Skills, Competences, Qualifications and Occupations), European Commission, https://esco.ec.europa.eu, EU content under CC BY 4.0 (notice https://esco.ec.europa.eu/en/copyright-notice-esco-skills-competences). Attribution to show on the site: "Este servicio usa la clasificacion ESCO de la Comision Europea." (This service uses the European Commission's ESCO classification.) Changes: selected subset, labels filtered and combined with hand-written terms.

## Known limits

- The slug guess can hit another company that uses the same slug (Greenhouse `board_name` is stored for review).
- Workday: the undocumented API may change; the listing is capped at 2000; `posted_at` is only the day. It answers 429 even at 1 request per second: in the 2026-12-02 run, 14 of 18 sites stayed partial (nothing was closed). Without detail there is no description and many postings have no location ("2 Locations"), which is why its `needs_review` is high. An ISO code at the start ("PH, Taguig") is used as the country. Underscores in a location name are read as spaces ("GCG_Colombia_Bogota", Goddard Catering Group), so the country is found without detail.
- Personio, Teamtailor and Recruitee by slug guess over YC: 6 boards in 212 companies, and generic slugs (`escape`, `picnic`, `joy`) may be another company. A nonexistent Personio tenant answers robots `Disallow: /` and is stored as `blocked`.
- JazzHR and JOIN: without detail (due to the `--details` cap) there is no description; eligibility comes only from the location.
- Free-text salary is only taken if there is a range with a currency symbol, context words and a clear period.
- Cities: only a list of cities common in tech. Extend `geo.py` based on what shows up in `needs_review`.
