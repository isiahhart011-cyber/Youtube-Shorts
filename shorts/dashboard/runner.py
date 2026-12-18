"""Background worker for the dashboard: runs queued jobs one at a time and records a live activity feed.

One worker thread keeps CPU-heavy work (Whisper, FFmpeg) from piling up and keeps the per-job
log file (core.logging.job_log) from mixing two jobs together.
"""
from __future__ import annotations

import logging
import queue
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from shorts.core import db
from shorts.core.config import Settings
from shorts.core.errors import ShortsError, StageError
from shorts.core.logging import LOGGER_NAME, get_logger, job_log
from shorts.core.stage import StageContext, execute

log = get_logger("dashboard")


@dataclass
class Task:
    """One unit of queued work: a job through stages, or one stage for a job."""

    job_id: int
    until: str | None = "reviewer"
    stage: str | None = None   # run only this stage
    force: bool = False


@dataclass
class Activity:
    """One line of the live feed."""

    seq: int
    at: str
    level: str
    agent: str
    job_id: int | None
    message: str

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class ActivityFeed(logging.Handler):
    """A logging handler that keeps the last `size` INFO+ records from the `shorts` logger in memory."""

    def __init__(self, runner: "Runner", size: int = 500) -> None:
        super().__init__(level=logging.INFO)
        self.runner = runner
        self.items: deque[Activity] = deque(maxlen=size)
        self._seq = 0
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad log call must never break a stage
            return
        agent = record.name.split(".", 1)[1] if "." in record.name else "eddie"
        self.add(agent, message, record.levelname, self.runner.current_job)

    def add(self, agent: str, message: str, level: str = "INFO", job_id: int | None = None) -> None:
        with self._lock:
            self._seq += 1
            self.items.append(Activity(self._seq, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                       level, agent, job_id, message))

    def since(self, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            items = [a.as_dict() for a in self.items if a.seq > after]
        return items[-limit:]


@dataclass
class Runner:
    """Owns the work queue and the worker thread."""

    settings: Settings
    current_job: int | None = None
    current_stage: str | None = None
    pending: list[int] = field(default_factory=list)
    _queue: "queue.Queue[Task | None]" = field(default_factory=queue.Queue)
    _thread: threading.Thread | None = None

    def __post_init__(self) -> None:
        self.feed = ActivityFeed(self)
        root = logging.getLogger(LOGGER_NAME)
        if root.getEffectiveLevel() > logging.INFO:  # the CLI sets this up; tests and embedders may not
            root.setLevel(logging.INFO)
        root.addHandler(self.feed)

    # --- lifecycle --------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="eddie-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._queue.put(None)
        logging.getLogger(LOGGER_NAME).removeHandler(self.feed)

    def submit(self, task: Task) -> None:
        self.pending.append(task.job_id)
        what = f"stage {task.stage}" if task.stage else f"pipeline until {task.until or 'poster'}"
        self.feed.add("eddie", f"job {task.job_id} queued ({what})", job_id=task.job_id)
        self._queue.put(task)

    def status(self) -> dict[str, Any]:
        return {"busy": self.current_job is not None, "current_job": self.current_job,
                "current_stage": self.current_stage, "queued": list(self.pending)}

    def wait_idle(self, timeout: float | None = None) -> None:
        """Block until every queued task has finished (used by tests)."""
        done = threading.Event()

        def waiter() -> None:
            self._queue.join()
            done.set()
        threading.Thread(target=waiter, daemon=True).start()
        done.wait(timeout)

    # --- work -------------------------------------------------------------
    def _set_stage(self, name: str) -> None:
        self.current_stage = name

    def _loop(self) -> None:
        conn = db.connect(self.settings.db_path)
        try:
            while True:
                task = self._queue.get()
                if task is None:
                    self._queue.task_done()
                    return
                try:
                    self._run(task, conn)
                except Exception as exc:  # noqa: BLE001 - keep the worker alive whatever happens
                    self.feed.add("eddie", f"job {task.job_id}: worker error {type(exc).__name__}: {exc}", "ERROR", task.job_id)
                    log.debug("worker error", exc_info=True)
                finally:
                    if task.job_id in self.pending:
                        self.pending.remove(task.job_id)
                    self.current_job = None
                    self.current_stage = None
                    self._queue.task_done()
        finally:
            conn.close()

    def _run(self, task: Task, conn) -> None:
        from shorts.pipeline import make_stage, run_job
        job = db.get_job(conn, task.job_id)
        if job is None:
            self.feed.add("eddie", f"job {task.job_id} no longer exists", "ERROR")
            return
        self.current_job = job.id
        ctx = StageContext(settings=self.settings, conn=conn, force=task.force)
        if task.stage:
            self.current_stage = task.stage
            db.set_job_status(conn, job.id, "running")
            with job_log(self.settings.job_dir(job.id)):
                try:
                    execute(make_stage(task.stage), job, ctx)
                except StageError as exc:
                    db.set_job_status(conn, job.id, "failed", f"{task.stage}: {exc.message}")
                    return
            reached_end = task.stage == "poster" or db.last_stage_status(conn, job.id, "poster") == "done"
            db.set_job_status(conn, job.id, "done" if reached_end else "pending")
            return
        try:
            ok = run_job(job, ctx, until=task.until, on_stage=self._set_stage)
        except ShortsError as exc:
            db.set_job_status(conn, job.id, "failed", exc.message)
            ok = False
        self.feed.add("eddie", f"job {job.id} {'finished' if ok else 'stopped with an error'}",
                      "INFO" if ok else "ERROR", job.id)
