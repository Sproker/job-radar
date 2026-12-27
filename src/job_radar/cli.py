import argparse
import sys
from pathlib import Path

from loguru import logger

from job_radar.logging_setup import configure_logging

from job_radar.config import AppSettings, ConfigError, list_sites, load_app_settings, load_site
from job_radar.fetcher import FetchError, HttpFetcher
from job_radar.models import Job
from job_radar.pipeline import scrape_site
from job_radar.storage import JobStore

DEFAULT_CONFIG_DIR = Path("config")


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return the process exit code (0 ok, 1 scrape failed, 2 bad usage/config)."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        settings = load_app_settings(args.config_dir)
        configure_logging(settings.log_level)
        if args.command == "scrape":
            site_names = _resolve_site_names(parser, args)
            return _scrape(
                args.config_dir, settings, site_names, args.max_pages, not args.no_details
            )
        return _show(settings, args.limit, args.include_hidden)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="job-radar", description="Scrape Estonian job boards.")
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=DEFAULT_CONFIG_DIR,
        help="folder with app.yaml and sites/ (default: ./config)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    scrape = commands.add_parser("scrape", help="fetch jobs and store the new ones")
    scrape.add_argument("site", nargs="?", help="site name, e.g. cv_ee")
    scrape.add_argument("--all", action="store_true", help="scrape every configured site")
    scrape.add_argument(
        "--max-pages", type=_positive_int, help="fetch at most this many pages per site"
    )
    scrape.add_argument(
        "--no-details", action="store_true", help="only fetch search pages, not job detail pages"
    )

    show = commands.add_parser("show", help="print the most recently added jobs")
    show.add_argument("--limit", type=_positive_int, default=20, help="how many jobs (default: 20)")
    show.add_argument(
        "--include-hidden",
        action="store_true",
        help="also show expired jobs and jobs whose page is unavailable",
    )
    return parser


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _resolve_site_names(parser: argparse.ArgumentParser, args: argparse.Namespace) -> list[str]:
    available = list_sites(args.config_dir)
    if args.all:
        if args.site:
            parser.error("give a site name or --all, not both")
        return available
    if not args.site:
        parser.error("give a site name or --all")
    if args.site not in available:
        parser.error(f"unknown site {args.site!r}; available: {', '.join(available) or 'none'}")
    return [args.site]


def _scrape(
    config_dir: Path,
    settings: AppSettings,
    site_names: list[str],
    max_pages: int | None,
    fetch_details: bool,
) -> int:
    headers = {"User-Agent": settings.user_agent, "Accept-Language": settings.accept_language}
    failed_sites: list[str] = []

    with JobStore(settings.db_path) as store:
        for name in site_names:
            # Only expected failures are caught, so one broken site does not stop
            # the others. A genuine bug still crashes with a full traceback.
            try:
                site = load_site(config_dir, name)
                with HttpFetcher(site.request, headers) as fetcher:
                    summary = scrape_site(
                        site, fetcher, store, settings.failures_dir, max_pages, fetch_details
                    )
                if summary.details_aborted or summary.listing_broken:
                    failed_sites.append(name)
            except (ConfigError, FetchError) as exc:
                logger.error("Scraping {} failed: {}", name, exc)
                failed_sites.append(name)

    if failed_sites:
        logger.error("Failed sites: {}", ", ".join(failed_sites))
        return 1
    return 0


def _show(settings: AppSettings, limit: int, include_hidden: bool) -> int:
    with JobStore(settings.db_path) as store:
        jobs = store.recent_jobs(limit, include_hidden)
    if not jobs:
        print("No jobs stored yet. Run `job-radar scrape <site>` first.")
        return 0
    for job in jobs:
        print(_format_job(job))
    return 0


def _format_job(job: Job) -> str:
    details = " | ".join(
        [job.company or "-", job.location or "-", job.work_mode or "-", _format_salary(job)]
    )
    return f"{job.title}\n  {details}\n  {job.url}"


def _format_salary(job: Job) -> str:
    if job.salary_min is None:
        return "-"
    unit = f"EUR/{job.salary_period}" if job.salary_period else "EUR"
    if job.salary_max is None:
        return f"from {job.salary_min:g} {unit}"
    if job.salary_max == job.salary_min:
        return f"{job.salary_min:g} {unit}"
    return f"{job.salary_min:g}-{job.salary_max:g} {unit}"
