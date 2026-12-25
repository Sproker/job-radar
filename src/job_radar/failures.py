from datetime import datetime, timezone
from pathlib import Path

from loguru import logger


def save_failure_page(directory: Path, site: str, reason: str, html: str) -> Path:
    """Write the page to disk so a human (or later, an AI) can see what changed."""
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"{site}_{timestamp}_{reason}.html"
    path.write_text(html, encoding="utf-8")
    logger.warning("Saved page for inspection: {}", path)
    return path
