# job-radar

A config-driven scraper for Estonian job boards. Everything specific to a site
(URLs, pagination, CSS selectors) lives in a YAML file. A small generic engine
runs those files and stores the results in SQLite.

## Setup

Requires Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
```

## Usage

Run from the project root (the folder containing `config/`):

```bash
job-radar scrape cv_ee                # scrape one site
job-radar scrape --all                # scrape every site in config/sites/
job-radar scrape cv_ee --max-pages 1  # quick trial run
job-radar show --limit 10             # print the newest stored jobs
```

`python -m job_radar ...` works the same way.

Exit codes: `0` success, `1` a site failed to scrape, `2` bad usage or invalid
configuration.

Data is written to `data/jobs.sqlite3`. HTML of pages that looked wrong is saved
to `data/failures/`. Both are git-ignored.

## How it works

```
search page -> parse job cards -> skip jobs already stored -> store the new ones
```

Pages are fetched one at a time, with a delay and random jitter between requests,
and the scraper stops at the first short or empty page.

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

`config/sites/<name>.yaml` describes one site. Each job field is extracted by a
small recipe: find an element with CSS, take its text or an attribute, optionally
narrow it with a regex, optionally convert it.

```yaml
title:
  css: 'h2.vacancy-item__title a'
  required: true            # a card without a title is skipped and logged
salary_min:
  css: '[data-testid^="vacancy-item-salary-"] .salary-label'
  regex: '(\d+)'            # first number in the text
  transform: int
```

Transforms: `url` (make absolute), `int`, `date_dmy` (`dd.mm.yyyy`). Configuration
is validated at startup, so typos, unknown fields and invalid regexes are reported
immediately. YAML files must be saved as UTF-8.

## Stored data

| Field | Notes |
|---|---|
| `source`, `source_id` | Together they identify a job |
| `title`, `url`, `company` | |
| `location`, `work_mode` | City, and e.g. "Kaugtöö" (remote) when shown |
| `date_label` | Exactly as shown, e.g. "Uuendatud 2 päeva eest". Not parsed, because the sites use relative dates |
| `expires_at` | Application deadline |
| `salary_min`, `salary_max` | "from X": min only. Range: both. Single amount: both equal. Nothing shown: both empty |
| `first_seen_at`, `last_seen_at` | Our own UTC timestamps |

## When a site changes its layout

The scraper logs an error if page 1 has no job cards, and a warning for each card
it had to skip. In both cases it saves the page to `data/failures/`. Open that file,
find the new markup, and update the matching selector in `config/sites/<site>.yaml`.
No Python changes are needed.

## Design decisions

- **Selectors in config, not code.** A layout change is a one-line YAML edit,
  and a site's behaviour can be reviewed without reading Python.
- **Validation at the boundaries.** Pydantic checks both the configuration and
  every parsed job, so bad data fails loudly where it enters.
- **SQLite with plain SQL.** One file, no server, enough for this data size.
  The primary key makes duplicates impossible.
- **Sequential, polite fetching.** One request at a time with a delay and jitter.
  Only temporary errors (429, 5xx, network) are retried. A 403 is never retried.
- **Small interfaces.** The pipeline depends on a `Fetcher` protocol, not on
  httpx, so a browser-based fetcher can be added later without touching it.
- **Failures contained at the smallest unit.** A broken card is skipped, a broken
  page is saved for inspection, and a broken site does not stop the others.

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
    ├── models.py
    ├── parsers.py
    ├── pipeline.py
    └── storage.py
```