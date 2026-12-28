# job-radar

A config-driven scraper for Estonian job boards. Everything specific to a site
(URLs, pagination, CSS selectors) lives in a YAML file. A small generic engine
runs those files and stores the results in SQLite.

## Setup

Requires Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

## Usage

Run from the project root (the folder containing `config/`):

```bash
job-radar scrape cv_ee                # scrape one site, including detail pages
job-radar scrape --all                # scrape every site in config/sites/
job-radar scrape cv_ee --max-pages 1  # quick trial run
job-radar scrape cv_ee --no-details   # search pages only
job-radar show --limit 10             # print the newest stored jobs
job-radar show --include-hidden       # also show expired / unavailable jobs
```

`python -m job_radar ...` works the same way.

Exit codes: `0` success, `1` a site failed to scrape (a search page could not be
fetched, page 1 had no job cards, a page had cards but none could be parsed, or
too many detail pages failed in a row), `2` bad usage or invalid configuration.

Data is written to `data/jobs.sqlite3`. HTML of pages that looked wrong is saved
to `data/failures/`. Both are git-ignored.

## How it works

```
search page -> parse job cards -> store new jobs, update known ones

detail page (for listed jobs without one) -> parse -> store
```

Pages are fetched one at a time, with a delay and random jitter between requests.
Search results are requested newest first and pagination stops at the first
short or empty page.

A job that is already stored is updated with the latest values from the search
page, so changed deadlines and salaries are picked up. `first_seen_at` is kept.
Detail pages that were read successfully are not fetched again.

The second stage fetches the detail page of every job that is still listed and
has no detail record yet. That covers new jobs, jobs from earlier runs, and jobs
whose detail fetch failed last time. Jobs that are no longer listed are skipped.

| Module | Responsibility |
|---|---|
| `config.py` | Loads and validates the YAML configuration |
| `models.py` | The `Job` and `JobDetail` schemas |
| `fetcher.py` | HTTP with per-site delay, jitter and retries |
| `parsers.py` | Runs the configured selectors against HTML |
| `storage.py` | SQLite storage, deduplicated by `(source, source_id)` |
| `pipeline.py` | Ties the steps together for one site |
| `failures.py` | Saves the raw HTML of pages that looked wrong |
| `cli.py` | The `scrape` and `show` commands |

## Configuration

`config/app.yaml` holds global settings (database path, log level, user agent).

`config/sites/<name>.yaml` describes one site. Each field is extracted by a
small recipe: find an element with CSS, take its text or an attribute, optionally
narrow it with a regex, optionally convert it.

```yaml
title:
  css: 'h2.vacancy-item__title a'
  required: true            # a card without a title is skipped and logged
salary_min:
  css: '[data-testid^="vacancy-item-salary-"] .salary-label'
  regex: '((?:\d{1,3}(?:\s\d{3})+|\d+)(?:[.,]\d{1,2})?)'  # first amount, e.g. "2 500" or "7,92"
  transform: number
```

Options: `attr` (read an attribute instead of text), `regex`, `transform`
(`url` makes a link absolute, `number` reads amounts such as `2 500` or
`7,92`, `date_dmy` for `dd.mm.yyyy`), `required`,
and `multiline` (keep paragraphs and list items, used for descriptions).
Configuration is validated at startup, so typos, unknown fields and invalid
regexes are reported immediately. YAML files must be saved as UTF-8.

## Stored data

**Jobs** (from the search pages):

| Field | Notes |
|---|---|
| `source`, `source_id` | Together they identify a job |
| `title`, `url`, `company` | |
| `location`, `work_mode` | City, and e.g. "Kaugtöö" (remote) when shown |
| `date_label` | Exactly as shown, e.g. "Uuendatud 2 päeva eest". Not parsed, because the sites use relative dates |
| `expires_at` | Application deadline |
| `salary_min`, `salary_max` | "from X": min only. Range: both. Single amount: both equal. Nothing shown: both empty. Decimals are kept |
| `salary_period` | The unit shown after the amount, e.g. "tunnis" (per hour). Empty when none is shown |
| `first_seen_at`, `last_seen_at` | Our own UTC timestamps |

A database created before `salary_period` existed gets the column automatically
on the next run.

**Job details** (from each job's own page):

| Field | Notes |
|---|---|
| `status` | `ok`, or `unavailable` when the job's page is broken or gone |
| `description` | The posting as text, with paragraphs and bullet lists kept |
| `image_url` | The posting is a picture of text (not read; needs OCR) |
| `iframe_url` | The posting is embedded from another recruiting system (not followed) |
| `work_time` | e.g. "Täistööaeg" (full-time) |
| `checked_at` | When the page was last checked |

## Hidden jobs

`show` hides jobs whose deadline has passed and jobs whose detail page is
unavailable. They stay in the database; `--include-hidden` shows them.

A job is marked unavailable only when the server answers 404, 410 or 500 for its
page (a 500 is retried first). Blocks (403, 429) and network errors never mark a
job, because they say nothing about the posting. Unavailable jobs are rechecked
after a day. If five detail pages fail in a row, the detail stage stops, assuming
we are blocked or the layout changed. Removed postings (404, 410) do not count
toward that limit.

## When a site changes its layout

The scraper logs an error if search page 1 has no job cards, and a warning for
each card or detail page it could not parse. It exits with code `1` if page 1 has
no cards or a page has cards but none can be parsed. It saves the page to
`data/failures/` (one example per run for detail pages). Open that file, find the
new markup, and update the matching selector in `config/sites/<site>.yaml`.
No Python changes are needed.

## Design decisions

- **Selectors in config, not code.** A layout change is a one-line YAML edit,
  and a site's behaviour can be reviewed without reading Python.
- **Validation at the boundaries.** Pydantic checks both the configuration and
  every parsed record, so bad data fails loudly where it enters.
- **SQLite with plain SQL.** One file, no server, enough for this data size.
  The primary key makes duplicates impossible.
- **Sequential, polite fetching.** One request at a time with a delay and jitter.
  Network errors and the statuses 429, 500 and 502-504 are retried. A 403 is
  not.
- **Small interfaces.** The pipeline depends on a `Fetcher` protocol, not on
  httpx, so a browser-based fetcher can be added later without touching it.
- **Failures contained at the smallest unit.** A broken card is skipped, a broken
  page is saved for inspection, a broken detail page is recorded, and a broken
  site does not stop the others.
- **Record everything, filter on display.** Expired and unavailable jobs are
  stored and hidden by a query, so nothing is lost if the rules change.

## Project layout

```
job-radar/
├── pyproject.toml
├── config/
│   ├── app.yaml
│   └── sites/cv_ee.yaml
└── src/job_radar/
    ├── __init__.py
    ├── __main__.py
    ├── cli.py
    ├── config.py
    ├── failures.py
    ├── fetcher.py
    ├── logging_setup.py
    ├── models.py
    ├── parsers.py
    ├── pipeline.py
    └── storage.py
```