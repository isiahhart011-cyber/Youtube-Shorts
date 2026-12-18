"""run_pipeline(): Scout, then every pending job through the stages in order."""
from __future__ import annotations

from shorts.core import db
from shorts.core.config import Settings
from shorts.core.errors import StageError
from shorts.core.logging import get_logger, job_log
from shorts.core.models import Job
from shorts.core.stage import Stage, StageContext, execute

log = get_logger("pipeline")

STAGE_ORDER = ["ingest", "clip_selector", "editor", "metadata", "reviewer", "poster"]
ALL_STAGES = ["scout", *STAGE_ORDER, "analyst"]


def make_stage(name: str) -> Stage:
    """The Stage object for a name."""
    if name == "ingest":
        from shorts.stages.ingest import IngestStage
        return IngestStage()
    if name == "clip_selector":
        from shorts.stages.clip_selector import ClipSelectorStage
        return ClipSelectorStage()
    if name == "editor":
        from shorts.stages.editor import EditorStage
        return EditorStage()
    if name == "metadata":
        from shorts.stages.metadata import MetadataStage
        return MetadataStage()
    if name == "reviewer":
        from shorts.stages.reviewer import ReviewerStage
        return ReviewerStage()
    if name == "poster":
        from shorts.stages.poster import PosterStage
        return PosterStage()
    if name == "analyst":
        from shorts.stages.analyst import AnalystStage
        return AnalystStage()
    raise ValueError(f"unknown stage {name!r}; choose from {', '.join(ALL_STAGES)}")


def run_job(job: Job, ctx: StageContext, until: str | None = None, stages: list[str] | None = None,
            on_stage=None) -> bool:
    """Run one job through the stages. Stops at the first failure. Returns True when every stage ran.

    `on_stage(name)` is called before each stage starts (the dashboard uses it to show the active agent).
    """
    order = stages or STAGE_ORDER
    if until:
        if until not in order:
            raise ValueError(f"--until must be one of {', '.join(order)}")
        order = order[: order.index(until) + 1]
    db.set_job_status(ctx.conn, job.id, "running")
    with job_log(ctx.settings.job_dir(job.id)):
        for name in order:
            if on_stage is not None:
                on_stage(name)
            try:
                execute(make_stage(name), job, ctx)
            except StageError as exc:
                db.set_job_status(ctx.conn, job.id, "failed", f"{name}: {exc.message}")
                log.error("%s", exc)
                return False
    finished_all = order[-1] == STAGE_ORDER[-1]
    db.set_job_status(ctx.conn, job.id, "done" if finished_all else "pending")
    return True


def run_pipeline(settings: Settings, job_id: int | None = None, until: str | None = None, force: bool = False,
                 conn=None) -> dict[int, bool]:
    """With no job id: run Scout, then every pending or failed job. Returns {job_id: succeeded}."""
    conn = conn or db.connect(settings.db_path)
    ctx = StageContext(settings=settings, conn=conn, force=force)
    if job_id is not None:
        job = db.get_job(conn, job_id)
        if job is None:
            raise StageError("pipeline", job_id, f"No job with id {job_id}.", "List jobs with `shorts jobs`.")
        jobs = [job]
    else:
        from shorts.stages.scout import run_scout
        run_scout(settings, conn)
        jobs = db.list_jobs(conn, statuses=["pending", "failed", "running", "done"])
        # done jobs only re-run the Poster, which uploads clips approved since the last run
    results: dict[int, bool] = {}
    for job in jobs:
        if job.status == "done" and job_id is None:
            results[job.id] = run_job(job, ctx, stages=["poster"]) if until is None else True
            continue
        results[job.id] = run_job(job, ctx, until=until)
    if job_id is None and until is None:
        from shorts.stages.analyst import maybe_run_daily
        maybe_run_daily(settings, conn)  # once a day: pull views/retention and learn; never fails the run
    return results
