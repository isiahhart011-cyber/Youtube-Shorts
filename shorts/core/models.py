"""Plain dataclasses for rows the stages pass around."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field, fields
from typing import Any, TypeVar

T = TypeVar("T")


def from_row(cls: type[T], row: sqlite3.Row | None) -> T | None:
    """Build a dataclass from a sqlite3.Row, ignoring columns the class doesn't have."""
    if row is None:
        return None
    names = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    return cls(**{k: row[k] for k in row.keys() if k in names})


@dataclass
class Source:
    """A video Scout found."""

    key: str
    source_name: str
    source_type: str
    location: str
    rights: str
    title: str | None = None


@dataclass
class Job:
    """One source video moving through the pipeline."""

    id: int
    source_key: str
    source_type: str
    location: str
    rights: str
    status: str = "pending"
    created_at: str = ""
    updated_at: str = ""
    error: str | None = None


@dataclass
class Clip:
    """One candidate Short cut from a job's source."""

    id: int
    job_id: int
    start_s: float
    end_s: float
    score: float = 0.0
    reason: str = ""
    hook_line: str = ""
    selected_by: str = "llm"
    render_path: str | None = None
    thumb_path: str | None = None
    title: str | None = None
    description: str | None = None
    hashtags: str | None = None
    status: str = "selected"
    review_note: str | None = None
    reviewed_at: str | None = None
    checks: str | None = None

    @property
    def duration(self) -> float:
        return self.end_s - self.start_s

    @property
    def hashtag_list(self) -> list[str]:
        return json.loads(self.hashtags) if self.hashtags else []

    @property
    def check_results(self) -> dict[str, Any]:
        return json.loads(self.checks) if self.checks else {}


@dataclass
class Upload:
    """A YouTube upload attempt."""

    id: int
    clip_id: int
    video_id: str | None
    url: str | None
    privacy: str
    publish_at: str | None
    status: str
    uploaded_at: str | None
    error: str | None = None


@dataclass
class StageRun:
    """One run of one stage for one job."""

    id: int
    job_id: int
    stage: str
    status: str
    started_at: str
    finished_at: str | None = None
    error: str | None = None
    hint: str | None = None
    clip_id: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)
