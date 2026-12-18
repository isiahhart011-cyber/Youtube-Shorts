"""Agent 8, Analyst: pull views and retention for posted Shorts and feed what works back into clip scoring.

Once a day (during `shorts run`, or any time with `shorts analyze`):
1. For every Short uploaded 2 to 28 days ago, pull views, average view duration and percentage, likes, comments
   and subscribers gained from the YouTube Analytics API, and store a snapshot in the `analytics` table.
2. Score each Short 0-1 (reach against the channel median, plus retention); see performance.py.
3. After every `analyst.learn_every` newly measured Shorts, ask the LLM what the best ones share that the worst
   lack, and write config/prompts/<style>/learned_notes.md plus keyword_bonus.json. The Clip Selector reads both.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from shorts.core import db
from shorts.core.errors import ClaudeAnswerNeeded, ShortsError, StageError
from shorts.core.logging import get_logger
from shorts.core.models import Job
from shorts.core.stage import Stage, StageContext
from shorts.stages.analyst.performance import report_rows

log = get_logger("analyst")


def _day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def live_uploads(conn) -> list[dict[str, Any]]:
    """Real uploads (not dry runs) with the day each went live: the publish slot if scheduled, else the upload day."""
    out = []
    for r in conn.execute("SELECT video_id, uploaded_at, publish_at FROM uploads WHERE status='uploaded' AND video_id IS NOT NULL"):
        days = [d for d in (_day(r["uploaded_at"]), _day(r["publish_at"])) if d]
        if days:
            out.append({"video_id": r["video_id"], "live": max(days)})
    return out


def today_pacific() -> date:
    from shorts.stages.poster import pacific_date
    return date.fromisoformat(pacific_date())  # YouTube Analytics reports days in Pacific time


def pull(settings, conn, client=None, today: date | None = None) -> int:
    """Snapshot every Short that is old enough to have numbers and young enough to still be moving. Returns how many."""
    today = today or today_pacific()
    cfg = settings.analyst
    due = [u for u in live_uploads(conn) if cfg.min_age_days <= (today - u["live"]).days <= cfg.max_age_days]
    if not due:
        log.info("no Shorts between %d and %d days old to measure", cfg.min_age_days, cfg.max_age_days)
        return 0
    if client is None:
        from shorts.stages.analyst.fetch import analytics_client
        client = analytics_client(settings)
    from shorts.stages.analyst.fetch import fetch_metrics
    from googleapiclient.errors import HttpError
    start = min(u["live"] for u in due).isoformat()
    try:
        numbers = fetch_metrics(client, [u["video_id"] for u in due], start, today.isoformat())
    except HttpError as exc:
        hint = ("Enable the YouTube Analytics API in your Google Cloud project (docs/YOUTUBE_SETUP.md step 2), "
                "then run `uv run shorts auth youtube` again.") if exc.resp.status in (401, 403) else "Try again later."
        raise StageError("analyst", None, f"YouTube Analytics refused the request: {exc}", hint) from exc
    for video_id, metrics in numbers.items():
        db.save_snapshot(conn, video_id, today.isoformat(), metrics)
    log.info("measured %d Shorts (views and retention up to %s)", len(numbers), today.isoformat())
    return len(numbers)


def report(conn) -> list[dict[str, Any]]:
    """Every measured Short with its latest numbers and performance score, best first."""
    return report_rows(db.latest_snapshots(conn))


def maybe_learn(settings, conn, llm=None, force: bool = False) -> bool:
    """Rewrite the learned notes when enough new Shorts were measured since last time (or when forced)."""
    rows = report(conn)
    learned_at = int(db.get_meta(conn, "learned_at_count", "0") or 0)
    new = len(rows) - learned_at
    if len(rows) < 2:
        log.info("need at least 2 measured Shorts to compare; have %d", len(rows))
        return False
    if not force and new < settings.analyst.learn_every:
        log.info("%d new Shorts measured since the last lesson; learning again at %d", new, settings.analyst.learn_every)
        return False
    from shorts.stages.analyst.learn import learn
    if llm is None:
        from shorts.core.llm import LLMClient
        llm = LLMClient(settings, conn)
    try:
        learn(settings, llm, rows)
    except ClaudeAnswerNeeded as exc:
        log.info("%s", exc.message)
        return False
    db.set_meta(conn, "learned_at_count", str(len(rows)))
    db.set_meta(conn, "learned_on", datetime.now(timezone.utc).date().isoformat())
    return True


def run_analyst(settings, conn, client=None, llm=None, today: date | None = None, learn_now: bool = False) -> dict[str, Any]:
    """Pull today's numbers, then learn if it's time. Returns a short summary."""
    today = today or today_pacific()
    measured = pull(settings, conn, client, today)
    db.set_meta(conn, "last_pull", today.isoformat())
    learned = maybe_learn(settings, conn, llm, force=learn_now)
    return {"measured": measured, "tracked": len(report(conn)), "learned": learned}


def maybe_run_daily(settings, conn) -> dict[str, Any] | None:
    """Run once a day when it's on, signed in and something was really uploaded. Never fails the caller."""
    if not settings.analyst.enabled or not (settings.secrets_dir / "token.json").exists() or not live_uploads(conn):
        return None
    if db.get_meta(conn, "last_pull") == today_pacific().isoformat():
        return None
    try:
        return run_analyst(settings, conn)
    except ShortsError as exc:
        log.warning("Analyst skipped: %s (%s)", exc.message, exc.hint)
        return None


class AnalystStage(Stage):
    name = "analyst"
    skip_when_done = False  # the numbers change every day

    def run(self, job: Job, ctx: StageContext) -> None:
        run_analyst(ctx.settings, ctx.conn, llm=ctx.llm)
