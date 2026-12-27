
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from loguru import logger

from job_radar.config import ListingConfig, SiteConfig
from job_radar.failures import save_failure_page
from job_radar.fetcher import FetchError, Fetcher
from job_radar.models import Job
from job_radar.parsers import ParseError, parse_detail, parse_listing
from job_radar.storage import JobStore

# Statuses that mean the posting's own page is broken or gone. 403 and 429 are
# deliberately absent: they mean WE are blocked, which says nothing about the posting.
REMOVED_STATUS_CODES = frozenset({404, 410})
UNAVAILABLE_STATUS_CODES = REMOVED_STATUS_CODES | {500}
RECHECK_UNAVAILABLE_AFTER = timedelta(days=1)
MAX_CONSECUTIVE_FAILURES = 5  # then we assume we are blocked or the layout changed


@dataclass
class ScrapeSummary:
    """Counts describing one scrape of one site."""

    site: str
    pages_fetched: int = 0
    jobs_parsed: int = 0
    jobs_new: int = 0
    cards_skipped: int = 0
    details_saved: int = 0
    details_unavailable: int = 0
    details_failed: int = 0
    details_aborted: bool = False
    listing_broken: bool = False


def scrape_site(
        site: SiteConfig,
        fetcher: Fetcher,
        store: JobStore,
        failures_dir: Path,
        max_pages: int | None = None,
        fetch_details: bool = True,
) -> ScrapeSummary:
    """Scrape a site: store new jobs from the search pages, then fetch missing details.

    Raises FetchError if a search page cannot be fetched. Work done before the
    error is already saved, and the next run continues from there.
    """
    summary = ScrapeSummary(site=site.name)
    listed_jobs = _scrape_listing(site, fetcher, store, failures_dir, max_pages, summary)
    if fetch_details and site.detail is not None:
        _scrape_details(site, fetcher, store, failures_dir, listed_jobs, summary)

    logger.info(
        "{}: {} pages, {} jobs parsed, {} new, {} cards skipped | "
        "details: {} saved, {} unavailable, {} failed",
        site.name,
        summary.pages_fetched,
        summary.jobs_parsed,
        summary.jobs_new,
        summary.cards_skipped,
        summary.details_saved,
        summary.details_unavailable,
        summary.details_failed,
    )
    return summary


def _scrape_listing(
        site: SiteConfig,
        fetcher: Fetcher,
        store: JobStore,
        failures_dir: Path,
        max_pages: int | None,
        summary: ScrapeSummary,
) -> list[Job]:
    """Store the jobs from the search pages; return every job listed, in site order."""
    config = site.listing
    page_limit = config.max_pages if max_pages is None else min(max_pages, config.max_pages)
    known_ids = store.known_ids(site.name)
    listed_jobs: dict[str, Job] = {}

    for page_number in range(1, page_limit + 1):
        logger.info("Fetching {} page {}", site.name, page_number)
        html = fetcher.get(_page_url(config, page_number))
        result = parse_listing(html, site)

        summary.pages_fetched += 1
        summary.cards_skipped += result.cards_skipped

        if result.cards_found == 0:
            # Page 1 with no cards means a layout change or a block page.
            # A later empty page is just the end of the results.
            if page_number == 1:
                logger.error("{} page 1 has no job cards: layout changed or blocked?", site.name)
                save_failure_page(failures_dir, site.name, "page1-no-cards", html)
                summary.listing_broken = True
            break
        if result.cards_skipped:
            save_failure_page(failures_dir, site.name, f"page{page_number}-skipped-cards", html)

        if not result.jobs:
            summary.listing_broken = True  # cards exist, but none could be parsed

        # A job can appear twice if results shift between requests.
        unique_jobs = list({job.source_id: job for job in result.jobs}.values())
        summary.jobs_parsed += len(unique_jobs)
        summary.jobs_new += _save_jobs(unique_jobs, store, known_ids)
        for job in unique_jobs:
            listed_jobs.setdefault(job.source_id, job)

        if result.cards_found < config.page_size:
            break  # a short page is the last page
    else:
        logger.info("Stopped at the page limit ({}); there may be more jobs", page_limit)

    return list(listed_jobs.values())


def _scrape_details(
        site: SiteConfig,
        fetcher: Fetcher,
        store: JobStore,
        failures_dir: Path,
        listed_jobs: list[Job],
        summary: ScrapeSummary,
) -> None:
    """Fetch the detail page of every listed job that has none yet.

    Jobs no longer listed are skipped: their pages are most likely gone.
    """
    needing = store.ids_needing_details(site.name, RECHECK_UNAVAILABLE_AFTER)
    todo = [job for job in listed_jobs if job.source_id in needing]
    if not todo:
        logger.info("{}: no detail pages to fetch", site.name)
        return
    logger.info("{}: fetching {} detail pages", site.name, len(todo))

    consecutive_failures = 0
    saved_failure_example = False  # one saved page per run is enough to diagnose
    for position, job in enumerate(todo, start=1):
        logger.info("Detail {}/{}: {}", position, len(todo), job.title)
        try:
            html = fetcher.get(job.url)
            detail = parse_detail(html, site, job.source_id)
        except FetchError as exc:
            # A removed posting says nothing about whether the scraper works.
            if exc.status_code not in REMOVED_STATUS_CODES:
                consecutive_failures += 1
            if exc.status_code in UNAVAILABLE_STATUS_CODES:
                logger.warning("Job {} is unavailable: {}", job.source_id, exc)
                store.mark_unavailable(site.name, job.source_id)
                summary.details_unavailable += 1
            else:
                logger.warning("Could not fetch job {}: {}", job.source_id, exc)
                summary.details_failed += 1
        except ParseError as exc:
            consecutive_failures += 1
            summary.details_failed += 1
            logger.warning("Could not parse job {}: {}", job.source_id, exc)
            if not saved_failure_example:
                save_failure_page(failures_dir, site.name, f"detail-{job.source_id}", html)
                saved_failure_example = True
        else:
            consecutive_failures = 0
            store.save_detail(detail)
            summary.details_saved += 1

        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            logger.error(
                "{} detail pages failed in a row; stopping (blocked or layout changed?)",
                consecutive_failures,
            )
            summary.details_aborted = True
            break


def _page_url(config: ListingConfig, page_number: int) -> str:
    offset = (page_number - 1) * config.page_size
    return config.url_template.format(limit=config.page_size, offset=offset)


def _save_jobs(jobs: list[Job], store: JobStore, known_ids: set[str]) -> int:
    """Insert new jobs, refresh known ones, and return how many were new."""
    new_jobs = [job for job in jobs if job.source_id not in known_ids]

    store.upsert_jobs(jobs)
    known_ids.update(job.source_id for job in new_jobs)
    return len(new_jobs)
