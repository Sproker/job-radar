import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urljoin

from loguru import logger
from parsel import Selector
from pydantic import ValidationError

from job_radar.config import FieldSpec, SiteConfig
from job_radar.models import Job, JobDetail

FieldValue = str | float | date | None


class ParseError(Exception):
    """A required value was missing from a page element."""


@dataclass(frozen=True)
class ListingResult:
    """What came out of one search results page."""

    jobs: list[Job]
    cards_found: int

    @property
    def cards_skipped(self) -> int:
        return self.cards_found - len(self.jobs)


def parse_listing(html: str, site: SiteConfig) -> ListingResult:
    """Parse one search results page into jobs.

    A card that fails is skipped and logged, so one broken card
    does not lose the other cards on the page.
    """
    config = site.listing
    cards = Selector(text=html).css(config.item_css)

    jobs: list[Job] = []
    for position, card in enumerate(cards, start=1):
        try:
            values = _extract_fields(card, config.fields, site.base_url)
            jobs.append(Job(source=site.name, **values))
        except (ParseError, ValidationError) as exc:
            logger.warning("Skipping card {} on {}: {}", position, site.name, exc)
    return ListingResult(jobs=jobs, cards_found=len(cards))


def parse_detail(html: str, site: SiteConfig, source_id: str) -> JobDetail:
    """Parse a job's own page.

    Raises ParseError if the page has no text, image or iframe content, which
    usually means the layout changed or we were served a different page.
    """
    if site.detail is None:
        raise ValueError(f"site {site.name!r} has no detail configuration")
    values = _extract_fields(Selector(text=html), site.detail.fields, site.base_url)
    detail = JobDetail(source=site.name, source_id=source_id, **values)
    if not detail.has_content:
        raise ParseError("no content found on the detail page")
    return detail


def extract_field(element: Selector, spec: FieldSpec, base_url: str) -> FieldValue:
    """Run one FieldSpec against an element; None if nothing usable is found."""
    target = _find_target(element, spec.css)
    if target is None:
        return None

    value = _read_value(target, spec)
    if value and spec.regex:
        value = _apply_regex(value.strip(), spec.regex)
    if not value:
        return None

    value = value.strip()
    if spec.transform:
        return _apply_transform(value, spec.transform, base_url)
    return value


def _extract_fields(
        element: Selector, fields: dict[str, FieldSpec], base_url: str
) -> dict[str, FieldValue]:
    values: dict[str, FieldValue] = {}
    for name, spec in fields.items():
        value = extract_field(element, spec, base_url)
        if value is None and spec.required:
            raise ParseError(f"required field {name!r} not found (css={spec.css!r})")
        values[name] = value
    return values


def _find_target(element: Selector, css: str) -> Selector | None:
    """The element a field is read from. A css of "." means the element itself."""
    if css == ".":
        return element
    matches = element.css(css)
    return matches[0] if matches else None


def _element_text(element: Selector) -> str:
    # Join text nodes with a space so words from neighbouring tags don't glue
    # together, then collapse whitespace (\s also matches &nbsp;).
    text = " ".join(element.xpath(".//text()").getall())
    return re.sub(r"\s+", " ", text).strip()


def _read_value(target: Selector, spec: FieldSpec) -> str | None:
    if spec.attr:
        return target.attrib.get(spec.attr)
    if spec.multiline:
        return _block_text(target)
    return _element_text(target)


# Block-level tags start and end a line; <br> is a hard line break.
_BLOCK_TAGS = frozenset(
    {"div", "p", "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "tr"}
)
_SKIPPED_TAGS = frozenset({"script", "style"})
_SOFT_BREAK = "\x00"  # marks a block boundary; runs of them become one newline


def _block_text(element: Selector) -> str:
    """Text of an element with its line structure kept.

    Block tags become line breaks, <br> a hard break (an empty <div><br></div>
    gives a blank line) and list items become "- " lines.
    """
    parts: list[str] = []
    _collect_text(element.root, parts)
    text = re.sub(f"{_SOFT_BREAK}+", "\n", "".join(parts))
    text = re.sub(r"[^\S\n]+", " ", text)  # collapse spaces and tabs, keep newlines
    text = "\n".join(line.strip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _collect_text(node: Any, parts: list[str]) -> None:  # node is an lxml element
    tag = node.tag
    if tag in _SKIPPED_TAGS:
        return
    if tag == "br":
        parts.append("\n")
        return
    if tag in _BLOCK_TAGS:
        parts.append(_SOFT_BREAK)
    if tag == "li":
        parts.append("- ")
    parts.append(node.text or "")
    for child in node:
        if isinstance(child.tag, str):  # comments have a non-string tag
            _collect_text(child, parts)
        parts.append(child.tail or "")
    if tag in _BLOCK_TAGS:
        parts.append(_SOFT_BREAK)


def _apply_regex(value: str, pattern: str) -> str | None:
    """Group 1 of the first match, or the whole match if the pattern has no group."""
    match = re.search(pattern, value)
    if match is None:
        return None
    return match.group(1) if match.re.groups else match.group(0)


def _apply_transform(value: str, transform: str, base_url: str) -> FieldValue:
    try:
        match transform:
            case "url":
                return urljoin(base_url, value)
            case "number":
                return float(re.sub(r"\s", "", value).replace(",", "."))
            case "date_dmy":
                return datetime.strptime(value, "%d.%m.%Y").date()
    except ValueError:
        logger.warning("Transform {!r} failed for value {!r}", transform, value)
    return None
