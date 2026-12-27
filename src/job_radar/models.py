from datetime import date

from pydantic import BaseModel, ConfigDict


class Job(BaseModel):
    """A job as listed on a search results page."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    source_id: str
    title: str
    url: str
    company: str | None = None
    location: str | None = None
    work_mode: str | None = None
    date_label: str | None = None
    expires_at: date | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_period: str | None = None


class JobDetail(BaseModel):
    """Content taken from a single job's own page.

    A posting is text, a picture of text, or an embedded page, so normally only
    one of the three content fields is filled.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    source_id: str
    description: str | None = None
    image_url: str | None = None
    iframe_url: str | None = None
    work_time: str | None = None

    @property
    def has_content(self) -> bool:
        return any((self.description, self.image_url, self.iframe_url))
