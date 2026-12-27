import sqlite3
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from job_radar.models import Job, JobDetail

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    source        TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    title         TEXT NOT NULL,
    url           TEXT NOT NULL,
    company       TEXT,
    location      TEXT,
    work_mode     TEXT,
    date_label TEXT,
    expires_at    TEXT,
    salary_min    INTEGER,
    salary_max    INTEGER,
    salary_period TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    PRIMARY KEY (source, source_id)
); 

CREATE TABLE IF NOT EXISTS job_details (
    source      TEXT NOT NULL,
    source_id   TEXT NOT NULL,
    status      TEXT NOT NULL,
    description TEXT,
    image_url   TEXT,
    iframe_url  TEXT,
    work_time   TEXT,
    checked_at  TEXT NOT NULL,
    PRIMARY KEY (source, source_id),
    FOREIGN KEY (source, source_id) REFERENCES jobs (source, source_id)
); \
"""

# Column names come from the Job model itself, so the two cannot drift apart
# silently. They are our own constants, never user input; values are always
# passed as bound parameters.
_JOB_COLUMNS = tuple(Job.model_fields)
_INSERT_JOB_SQL = (
    f"INSERT INTO jobs ({', '.join(_JOB_COLUMNS)}, first_seen_at, last_seen_at) "
    f"VALUES ({', '.join(':' + column for column in _JOB_COLUMNS)}, :now, :now)"
)
# A known job is refreshed from the listing; first_seen_at is kept.
_UPSERT_JOB_SQL = (
    f"{_INSERT_JOB_SQL} ON CONFLICT (source, source_id) DO UPDATE SET "
    + ", ".join(
        f"{column} = excluded.{column}"
        for column in (*_JOB_COLUMNS, "last_seen_at")
        if column not in ("source", "source_id")
    )
)

# A job's detail page was either read ("ok") or is broken or gone ("unavailable").
_STATUS_OK = "ok"
_STATUS_UNAVAILABLE = "unavailable"

_DETAIL_COLUMNS = tuple(JobDetail.model_fields)
_SAVE_DETAIL_SQL = (
    f"INSERT OR REPLACE INTO job_details ({', '.join(_DETAIL_COLUMNS)}, status, checked_at) "
    f"VALUES ({', '.join(':' + column for column in _DETAIL_COLUMNS)}, :status, :now)"
)

def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobStore:
    """Stores jobs, identified by (source, source_id)."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(path)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.executescript(_SCHEMA)
        self._add_missing_columns()

    def _add_missing_columns(self) -> None:
        """Upgrade databases created before salary_period existed."""
        columns = {row["name"] for row in self._connection.execute("PRAGMA table_info(jobs)")}
        if "salary_period" not in columns:
            with self._connection:
                self._connection.execute("ALTER TABLE jobs ADD COLUMN salary_period TEXT")

    def known_ids(self, source: str) -> set[str]:
        """Ids already stored for a source, used to skip jobs we have seen."""
        rows = self._connection.execute(
            "SELECT source_id FROM jobs WHERE source = ?", (source,)
        )
        return {row["source_id"] for row in rows}

    def upsert_jobs(self, jobs: Iterable[Job]) -> None:
        """Insert new jobs and update known ones, in one transaction."""
        now = _utc_now()
        rows = [{**job.model_dump(mode="json"), "now": now} for job in jobs]
        with self._connection:
            self._connection.executemany(_UPSERT_JOB_SQL, rows)

    def save_detail(self, detail: JobDetail) -> None:
        """Store a job's parsed detail page (replacing any earlier check)."""
        row = {**detail.model_dump(), "status": _STATUS_OK, "now": _utc_now()}
        with self._connection:
            self._connection.execute(_SAVE_DETAIL_SQL, row)

    def mark_unavailable(self, source: str, source_id: str) -> None:
        """Record that a job's detail page is broken or gone."""
        with self._connection:
            self._connection.execute(
                "INSERT OR REPLACE INTO job_details (source, source_id, status, checked_at) "
                "VALUES (?, ?, ?, ?)",
                (source, source_id, _STATUS_UNAVAILABLE, _utc_now()),
            )

    def ids_needing_details(self, source: str, recheck_unavailable_after: timedelta) -> set[str]:
        """Ids of jobs with no detail check yet, or an 'unavailable' one that is due a recheck."""
        cutoff = (datetime.now(timezone.utc) - recheck_unavailable_after).isoformat(
            timespec="seconds"
        )
        rows = self._connection.execute(
            "SELECT jobs.source_id FROM jobs "
            "LEFT JOIN job_details USING (source, source_id) "
            "WHERE jobs.source = :source AND ("
            "  job_details.status IS NULL "
            "  OR (job_details.status = :unavailable AND job_details.checked_at < :cutoff))",
            {"source": source, "unavailable": _STATUS_UNAVAILABLE, "cutoff": cutoff},
        )
        return {row["source_id"] for row in rows}

    def recent_jobs(self, limit: int = 20, include_hidden: bool = False) -> list[Job]:
        """The most recently added jobs, newest first.

        Hidden by default: jobs whose deadline has passed and jobs whose detail
        page is unavailable. They stay in the database either way.
        """
        visibility = (
            ""
            if include_hidden
            else "WHERE (jobs.expires_at IS NULL OR jobs.expires_at >= :today) "
                 "AND (job_details.status IS NULL OR job_details.status != :unavailable) "
        )
        rows = self._connection.execute(
            "SELECT jobs.* FROM jobs LEFT JOIN job_details USING (source, source_id) "
            f"{visibility}"
            "ORDER BY jobs.first_seen_at DESC, jobs.rowid ASC LIMIT :limit",
            {"today": date.today().isoformat(), "unavailable": _STATUS_UNAVAILABLE, "limit": limit},
        )
        return [Job(**{column: row[column] for column in _JOB_COLUMNS}) for row in rows]

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "JobStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
