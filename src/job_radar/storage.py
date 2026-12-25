import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from job_radar.models import Job

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    source        TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    title         TEXT NOT NULL,
    url           TEXT NOT NULL,
    company       TEXT,
    location      TEXT,
    work_mode     TEXT,
    published_raw TEXT,
    expires_at    TEXT,
    salary_min    INTEGER,
    salary_max    INTEGER,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    PRIMARY KEY (source, source_id)
); \
"""

# Column names come from the Job model itself, so the two cannot drift apart
# silently. They are our own constants, never user input; values are always
# passed as bound parameters.
_JOB_COLUMNS = tuple(Job.model_fields)
_INSERT_SQL = (
    f"INSERT INTO jobs ({', '.join(_JOB_COLUMNS)}, first_seen_at, last_seen_at) "
    f"VALUES ({', '.join(':' + column for column in _JOB_COLUMNS)}, :now, :now)"
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobStore:
    """Stores jobs, identified by (source, source_id)."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(path)
        self._connection.row_factory = sqlite3.Row
        self._connection.executescript(_SCHEMA)

    def known_ids(self, source: str) -> set[str]:
        """Ids already stored for a source, used to skip jobs we have seen."""
        rows = self._connection.execute(
            "SELECT source_id FROM jobs WHERE source = ?", (source,)
        )
        return {row["source_id"] for row in rows}

    def add_jobs(self, jobs: Iterable[Job]) -> None:
        """Insert new jobs in one transaction: all of them, or none."""
        now = _utc_now()
        rows = [{**job.model_dump(mode="json"), "now": now} for job in jobs]
        with self._connection:
            self._connection.executemany(_INSERT_SQL, rows)

    def mark_seen(self, source: str, source_ids: Iterable[str]) -> None:
        """Record that already-known jobs are still listed."""
        now = _utc_now()
        with self._connection:
            self._connection.executemany(
                "UPDATE jobs SET last_seen_at = ? WHERE source = ? AND source_id = ?",
                [(now, source, source_id) for source_id in source_ids],
            )

    def recent_jobs(self, limit: int = 20) -> list[Job]:
        """The most recently added jobs, newest first."""
        rows = self._connection.execute(
            "SELECT * FROM jobs ORDER BY first_seen_at DESC, rowid DESC LIMIT ?",
            (limit,),
        )
        return [Job(**{column: row[column] for column in _JOB_COLUMNS}) for row in rows]

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "JobStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
