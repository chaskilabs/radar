"""Dover (jobs.dover.com): census only, no jobs stored.

What robots allows: the sitemaps (jobs.dover.com/sitemap.xml -> /feed/careers_sitemap and
/feed/jobs_sitemap) and the job pages. But the pages are JavaScript shells (title "Dover", no
JSON-LD, no embedded data), and the data is served under /api/, which robots disallows for every
bot (also /.well-known/). So we only count companies and job URLs from the sitemap.
"""
import re

from net import default_client
from sources.common import Batch
from sources.sitemap import iter_sitemap

SOURCE = "dover"
FETCHABLE = False
SKIP_REASON = "job data only under /api/ (robots Disallow); pages are JS shells"
JOBS_SITEMAP = "https://jobs.dover.com/feed/jobs_sitemap"
CAREERS_SITEMAP = "https://jobs.dover.com/feed/careers_sitemap"
_JOB_RX = re.compile(r"^https://jobs\.dover\.com/([A-Za-z0-9_.-]+)/([0-9a-f-]{36})/?$")


def parse_job_url(loc):
    m = _JOB_RX.match(loc or "")
    return (m.group(1), m.group(2)) if m else None


def census(client=None, entries=None):
    """{company_slug: n_job_urls} from the jobs sitemap (or from given (loc, lastmod) entries)."""
    client = client or default_client()
    counts = {}
    for loc, _ in entries if entries is not None else iter_sitemap(client, JOBS_SITEMAP):
        p = parse_job_url(loc)
        if p:
            counts[p[0]] = counts.get(p[0], 0) + 1
    return counts


def probe(slug, client):
    return -3, None  # never fetched: see SKIP_REASON


def fetch(slug, client=None):
    b = Batch()
    b.complete = False
    b.note = SKIP_REASON
    return b


def normalize(raw, slug, company_name=None):
    raise NotImplementedError(SKIP_REASON)
