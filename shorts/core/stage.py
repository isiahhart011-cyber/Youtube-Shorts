"""Stage base class: records each run, skips finished work, writes outputs atomically."""
from __future__ import annotations

import json
import os
import sqlite3
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from shorts.core import db
from shorts.core.config import Settings
from shorts.core.errors import StageError
from shorts.core.logging import get_logger
from shorts.core.models import Job


@dataclass
class StageContext:
    """What a stage needs to do its work."""

    settings: Settings
    conn: sqlite3.Connection
    force: bool = False
    llm: Any = None  # an LLMClient; created lazily by stages that need it
    extra: dict[str, Any] = field(default_factory=dict)

    def job_dir(self, job: Job) -> Path:
        path = self.settings.job_dir(job.id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def get_llm(self, job: Job | None = None):
        """The shared LLM client, created on first use."""
        if self.llm is None:
            from shorts.core.llm import LLMClient
            self.llm = LLMClient(self.settings, self.conn)
        return self.llm


class Stage(ABC):
    """One agent. Subclasses set `name` and implement `run`."""

    name: str = "stage"
    #: when False the stage runs every time (e.g. the Poster, which picks up newly approved clips)
    skip_when_done: bool = True

    @abstractmethod
    def run(self, job: Job, ctx: StageContext) -> None:
        """Do the work for one job. Must be safe to rerun: skip outputs that already exist unless ctx.force."""

    def fail(self, job: Job | None, message: str, hint: str = "") -> StageError:
        """Build a StageError for this stage (raise the result)."""
        return StageError(self.name, job.id if job else None, message, hint)

    @property
    def log(self):
        return get_logger(self.name)


def execute(stage: Stage, job: Job, ctx: StageContext) -> str:
    """Run one stage for one job, recording it in stage_runs. Returns done, skipped or failed (raises on failure)."""
    log = get_logger("pipeline")
    if not job.rights:
        raise StageError(stage.name, job.id, "Job has no rights value; refusing to process it.",
                         "Add rights: own | permission | cc-by to the source in config.yaml.")
    if stage.skip_when_done and not ctx.force and db.last_stage_status(ctx.conn, job.id, stage.name) == "done":
        run_id = db.start_stage_run(ctx.conn, job.id, stage.name)
        db.finish_stage_run(ctx.conn, run_id, "skipped")
        log.info("job %s: %s already done, skipping (use --force to redo)", job.id, stage.name)
        return "skipped"
    run_id = db.start_stage_run(ctx.conn, job.id, stage.name)
    log.info("job %s: running %s", job.id, stage.name)
    try:
        stage.run(job, ctx)
    except StageError as exc:
        db.finish_stage_run(ctx.conn, run_id, "failed", exc.message, exc.hint)
        raise
    except NotImplementedError as exc:
        db.finish_stage_run(ctx.conn, run_id, "failed", f"{stage.name} is not built yet", str(exc))
        raise StageError(stage.name, job.id, f"{stage.name} is not built yet.", str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - record any crash, then re-raise as StageError
        db.finish_stage_run(ctx.conn, run_id, "failed", f"{type(exc).__name__}: {exc}", "Unexpected error; see job.log.")
        log.debug("unexpected error in %s", stage.name, exc_info=True)
        raise StageError(stage.name, job.id, f"Unexpected {type(exc).__name__}: {exc}", "See data/jobs/<id>/job.log for the traceback.") from exc
    db.finish_stage_run(ctx.conn, run_id, "done")
    return "done"


# --- atomic output helpers -------------------------------------------------

@contextmanager
def atomic_path(path: Path) -> Iterator[Path]:
    """Yield a temporary sibling path; rename it onto `path` only if the block succeeds."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.stem + ".tmp" + path.suffix)
    if tmp.exists():
        tmp.unlink()
    try:
        yield tmp
        if not tmp.exists():
            raise FileNotFoundError(f"{tmp} was not written")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def write_text_atomic(path: Path, text: str) -> None:
    """Write text to `path` via a temporary file and rename."""
    with atomic_path(path) as tmp:
        tmp.write_text(text, encoding="utf-8")


def write_json_atomic(path: Path, data: Any) -> None:
    """Write JSON to `path` via a temporary file and rename."""
    write_text_atomic(path, json.dumps(data, indent=2, ensure_ascii=False, default=str))


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
