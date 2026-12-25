from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from job_radar.config import ListingConfig, SiteConfig
from job_radar.failures import save_failure_page
from job_radar.fetcher import Fetcher
from job_radar.models import Job
from job_radar.parsers import parse_listing
from job_radar.storage import JobStore


@dataclass
class ScrapeSummary:
    """Counts describing one scrape of one site."""

    site: str
    pages_fetched: int = 0
    jobs_parsed: int = 0
    jobs_new: int = 0
    cards_skipped: int = 0


def scrape_site(
        site: SiteConfig,
        fetcher: Fetcher,
        store: JobStore,
        failures_dir: Path,
        max_pages: int | None = None,
) -> ScrapeSummary:
    """Scrape a site's search results and store the jobs not seen before.

    Raises FetchError if a page cannot be fetched. Pages handled before the
    error are already saved, and the next run treats them as known jobs.
    """
    config = site.listing
    page_limit = config.max_pages if max_pages is None else min(max_pages, config.max_pages)
    known_ids = store.known_ids(site.name)
    summary = ScrapeSummary(site=site.name)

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
            break
        if result.cards_skipped:
            save_failure_page(failures_dir, site.name, f"page{page_number}-skipped-cards", html)

        # A job can appear twice if results shift between requests.
        unique_jobs = list({job.source_id: job for job in result.jobs}.values())
        summary.jobs_parsed += len(unique_jobs)
        summary.jobs_new += _save_jobs(site.name, unique_jobs, store, known_ids)

        if result.cards_found < config.page_size:
            break  # a short page is the last page
    else:
        logger.info("Stopped at the page limit ({}); there may be more jobs", page_limit)

    logger.info(
        "{}: {} pages, {} jobs parsed, {} new, {} cards skipped",
        site.name,
        summary.pages_fetched,
        summary.jobs_parsed,
        summary.jobs_new,
        summary.cards_skipped,
    )
    return summary


def _page_url(config: ListingConfig, page_number: int) -> str:
    offset = (page_number - 1) * config.page_size
    return config.url_template.format(limit=config.page_size, offset=offset)


def _save_jobs(source: str, jobs: list[Job], store: JobStore, known_ids: set[str]) -> int:
    """Store the new jobs, mark the known ones as seen, and return how many were new."""
    new_jobs = [job for job in jobs if job.source_id not in known_ids]
    seen_ids = [job.source_id for job in jobs if job.source_id in known_ids]

    store.add_jobs(new_jobs)
    store.mark_seen(source, seen_ids)
    known_ids.update(job.source_id for job in new_jobs)
    return len(new_jobs)
