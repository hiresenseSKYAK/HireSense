# Fresh-job ingestion operations

HireSense serves its feed from MySQL. Provider calls run only in background
GitHub Actions; no homepage request waits for a provider. Existing IDs,
application URLs, interview routes and saved-job links are retained.

## Sources and cadence

`.github/workflows/crawl-jobs.yml` is the single schedule configuration:

| Source | Refresh | Status |
| --- | --- | --- |
| Greenhouse, Lever, Ashby | every 15 minutes | enabled, company boards in `backend/crawler/ats_registry.json` |
| LinkedIn and Handshake public discovery | every 6 hours | enabled; conservative existing cadence pending source-permission review. Handshake pages come from its sitemap (see below) |
| Adzuna official US API | hourly | disabled unless both Adzuna secrets are present |
| USAJOBS official search API | hourly | disabled unless both USAJOBS secrets are present |
| Link verification and 30-day age expiry | daily at 04:17 UTC | enabled |
| Employer-board disappearance check | every ATS run (15 minutes) | enabled; part of `crawler.crawl --source ats` |

GitHub scheduled workflows are best-effort, not a real-time SLA. A Render cron
job or always-on background worker may replace GitHub Actions, but **do not run
both schedulers concurrently**. Render must run the same commands with the
same MySQL credentials: `python -m database.migrate` first, `python -m
crawler.crawl --source ats --limit 300 --skip-cleanup` every 15 minutes,
separate `linkedin` and `handshake` crawls every 6 hours, `adzuna` and
`usajobs` hourly, and
`python -m services.updater` plus `python -m scripts.cleanup_stale_jobs
--apply` daily. Working directory is `backend`; install
`requirements-crawler.txt`. Disable Adzuna/USAJOBS tasks until their keys and
terms are approved. Do not attach this to the Render web request process.

### Handshake

Handshake has no public jobs API. The crawler reads its logged-out search
pages: `internships/<geo>/<role>/` (internships), `find-jobs/<geo>/<role>/`
(full-time and other jobs), `*/role/<role>/` (nationwide) and
`find-jobs/e/<employer>/`. Each page is a fixed snapshot of 15 job cards (50
on employer pages). There is no pagination: `?page=` is ignored, and "see all"
needs a Handshake login. Coverage comes from crawling every relevant page.

- **Which pages:** a live crawl reads `https://joinhandshake.com/sitemap.xml`
  and keeps pages matching the allowlists in `crawler/sources.py`:
  - `HANDSHAKE_GEOS`: Dallas, Fort Worth, remote, plus nationwide `role` pages
  - `HANDSHAKE_CORE_ROLE_SLUGS`: technology roles
  - `HANDSHAKE_ADJACENT_ROLE_SLUGS`: technology-adjacent categories such as
    mechanical engineering, architecture, marketing and consulting
  - `HANDSHAKE_EMPLOYER_SLUGS`: `"*"`, meaning every employer page

  This came to 152 pages on 2026-11-22. Handshake has no public keyword search:
  any category the sitemap does not list (for example `web-design` or
  `frontend`) returns 404. Titles such as front end, back end and web design
  are found inside the listed categories and accepted by
  `services/job_relevance.py`.
- **Order:** every run crawls the core pages first (DFW and remote technology
  roles, and the all-jobs pages for each location). The remaining pages rotate:
  each of the day's 4 runs starts at a different quarter of them, so a run that
  hits its time budget still leaves no page uncrawled for a whole day.
- **Fallback list:** if the sitemap cannot be read, the built-in
  `HANDSHAKE_URLS` list is used. `python -m scripts.validate_job_sources
  --source handshake` reports drift between the two.
- **Cards are screened before job pages are fetched:** senior or clearly
  unrelated titles, locations outside DFW with no remote option, and
  postings already handled this run are skipped. On all-jobs pages (a city's
  root page, employer pages) the title itself must show a technology signal.
- **Job page:** the posting's schema.org `JobPosting` supplies the
  description, employment type, pay and application deadline (`validThrough`).
  Postings whose deadline has passed are skipped. Non-internship roles must be
  full-time or contract; part-time-only student jobs are skipped.
- **Apply link:** an application/careers link in the description, then the
  employer's careers site, then the Handshake posting.
- **Failures are errors, not empty successes.** Each search records an
  `error_code` in `job_source_health`: `search_page_missing`,
  `structure_changed` (cards or `JobPosting` data missing), `blocked`
  (403/5xx/challenge page), `rate_limited`, `network_error`. Three refused
  postings in a row end a search. A rate limit or block also ends Handshake for
  the rest of that run and starts the one-hour cooldown.

## Credentials and onboarding

Existing `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` are required
for the crawler. Adzuna requires `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`; register
at [Adzuna Developer](https://developer.adzuna.com/) and review its
[API terms](https://developer.adzuna.com/docs/terms_of_service) before turning
it on. USAJOBS requires `USAJOBS_EMAIL` and `USAJOBS_API_KEY`; request the key
through [USAJOBS Developer](https://developer.usajobs.gov/). Both providers
remain off without complete credentials. Secrets belong in GitHub Actions
secrets or Render environment settings, never in `ats_registry.json` or logs.
Adzuna's current terms require a visible, linked Adzuna attribution on each
displayed ad and set default API quotas; the UI includes this attribution.
Verify that the intended ongoing use is licensed before adding credentials.

To add a company board, add `{company, provider, board_identifier,
enabled}` to the JSON registry and validate the board ID. The provider must be
`greenhouse`, `lever`, or `ashby`. Sync dates, failures and last job counts are
kept in `job_source_health`; they do not need manual registry edits. Large
registry expansions should be batched within the 15-minute run budget and
their public feed terms checked.
The initial registry preserves the six prior boards and adds Shield AI's
Lever board, which currently lists a Dallas-eligible summer software intern
role. This is a source expansion, not a claim that the role will remain open.

## Identity, freshness and failure safety

The first successful insert sets `first_seen_at` once. Every observed record
updates `last_seen_at`; direct employer and USAJOBS records also update
`last_verified_at`. Source `date_posted` is stored only when the source
provides a trustworthy publication date. `source_updated_at` is independent.
For Adzuna, `created` is the aggregator's ad date, not proof of the employer's
original publication time; the source badge and apply redirect remain visible.
The UI calls `first_seen_at` “New to HireSense,” never “Posted.” A local,
per-user last-visit marker drives “New for you.”

Stable provider IDs and canonical URLs resolve updates. `job_source_alias`
retains secondary provider IDs after a stronger source wins. Feed-level
dedupe also compares normalized company/title/location and near-identical
descriptions. A repost (same company, same title, same city or remote, and a
description that is an excerpt of the other or at least 90% the same words)
is shown once, even from the same source; this catches LinkedIn reposting one
opening under new job IDs. Roles with the same title but different
descriptions stay separate. Direct ATS wins over government, then Adzuna, then discovery
reposts. A provider exception is isolated and recorded without emptying the
database. 429s trigger a one-hour provider cooldown.

## Salaries

Each job stores one yearly figure: the midpoint of the posted range, converted to a yearly amount when the pay is hourly, daily, weekly, or monthly. ATS boards and Handshake provide structured pay data; LinkedIn and Handshake descriptions are read with `_extract_salary_from_description` and `_normalize_salary_to_annual` in `crawler/parsers/linkedin.py`.

Handshake internships store the pay for the internship's own length instead (`services/job_pay.py`):

- A stated length ("10-week program", "3-month internship") is used as written.
- A summer internship with no stated length counts as 12 weeks.
- Any other internship counts as a full year.
- Hours per week come from the posting; otherwise 20 for part-time-only postings and 40 for others.

So a summer internship at $25/hour stores $12,000, not $52,000. LinkedIn and ATS internships still store a yearly figure.

Safeguards against inflated salaries:

- Salary text that says it is yearly ("annually", "per year", "/yr") is never multiplied.
- Work-schedule phrases near the pay ("5 days per week", "40 hours a week") are ignored when guessing the pay period.
- Amounts of $15,000 or more are never treated as hourly, daily, or weekly pay. This also covers Handshake postings that label a monthly or yearly amount as hourly.
- A yearly result over $500,000 is discarded (`MAX_ANNUAL_SALARY`, and `MAX_STORED_SALARY` in `database/queries.py`), so the job shows "Not listed", or the description is used when the structured value was the bad one.

To repair salaries saved before these rules, run `python -m scripts.fix_salaries` from `backend` (dry run), then `python -m scripts.fix_salaries --apply`.

## Job lifecycle: when a job leaves the feed

A job is hidden (never deleted) by whichever of these happens first. Hidden
rows keep their ID so interview history and old links keep working.

1. **30-day age limit (`status = 'expired'`).** A job's age is its source
   `date_posted`; when the source gives no posting date, the day the crawler
   first found it (`first_seen_at`) is used. The API never returns a job older
   than 30 days, and the daily `scripts.cleanup_stale_jobs --apply` step marks
   those rows `expired`. Change the limit with the `JOB_MAX_AGE_DAYS`
   environment variable.
2. **Gone from the employer's own board (`status = 'closed'`).** After every
   complete, error-free Greenhouse/Lever/Ashby crawl of a board (the board was
   not cut off by the per-search limit), jobs listed on it reset
   `missed_snapshots` to 0 and that board's other active jobs get +1. A job
   missing from **two complete crawls in a row** (about 30 minutes at the
   15-minute cadence) is closed. A board that returns zero jobs is ignored
   rather than closing everything. Requires migration 008.
3. **Dead application link (`possibly_closed`, then `closed`).** The daily link
   checker (`services.updater`) now checks every visible job, not only old
   ones: never-checked jobs first, `possibly_closed` jobs daily, everything
   else every 3 days.
   - **LinkedIn jobs** are checked through LinkedIn's public guest endpoint
     (`/jobs-guest/jobs/api/jobPosting/<id>`), because the normal
     `linkedin.com/jobs/view/...` link always answers automated requests with
     a redirect or login wall and could never be classified. A LinkedIn job is
     shown only while its posting has an Apply button. When LinkedIn shows
     "No longer accepting applications", the posting page has no Apply button,
     or the posting returns 404, the job is closed immediately. LinkedIn jobs
     are rechecked daily (not every 3 days). The crawler applies the same
     rule, so closed or unappliable LinkedIn postings are never added.
     LinkedIn checks are spaced 2 seconds apart and pause 30 seconds after a
     429. To check every visible LinkedIn job right away, run
     `python -m services.updater --linkedin-sweep` from `backend`.
   - **Other links** are followed through redirects. A final 404/410 or an
     explicit "no longer accepting" page marks the job `possibly_closed`, and
     a second confirmation at least a day later closes it.
   - 403/429/5xx, timeouts, and a redirect that ends on a normal page (for
     example a company careers home page) are treated as "can't tell" and
     never close a job; those jobs leave through the 30-day age limit instead.
   - The checker stops after `UPDATER_MAX_RUNTIME_SEC` (default 25 minutes)
     so the daily job finishes inside the 45-minute workflow timeout;
     unchecked jobs go first the next day.

Hidden jobs stay hidden when a crawler sees them again:

- `expired` jobs come back only if the source now reports a posting date
  within the age limit (a genuine repost).
- `closed` jobs come back only if they reappear on their employer's own board
  (Greenhouse/Lever/Ashby). Showing up again in a LinkedIn or Handshake search
  is not enough.

## Diagnostics and rollout

Run `python -m scripts.report_ingestion_health` privately from `backend` for
per-source success/failure times, failure counts, last job count, duration and
rate-limit state, plus jobs added today, lifecycle counts, early-career/tech/
DFW coverage and visible duplicate rate. Broken-link rate and resume relevance
remain unreported until a live validation sample/user context exists. Crawl logs report
fetched, inserted, updated, duplicates merged, closure signals, fetch errors
and duration without URLs containing credentials. Do not expose the health
report as a public route.

Roll out by backing up MySQL, applying migration 006, then deploying code and
the scheduler. Run one manual workflow dispatch and inspect health before
relying on cadence. `first_seen_at` for legacy records remains the date it
was originally introduced by migration 003, not a reconstructed publication
date. No live provider volume or broken-link percentage can be guaranteed
without keys and a production run. Target a curated 300–1,000 relevant fresh
DFW/remote technical roles, not raw nationwide volume. The default feed is
DFW plus US remote; the user can explicitly select remote, Texas or
nationwide. Ranking favors early-career tech, DFW, freshness, and direct
sources while leaving explicit broader filters available.
