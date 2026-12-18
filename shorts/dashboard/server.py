"""Eddie the Editor: a local web dashboard over the Shorts pipeline.

Start it with `uv run shorts dashboard`, then open http://127.0.0.1:8000.
Paste a YouTube link, watch each agent work, review the finished Shorts and post them.
"""
from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from shorts.core import db
from shorts.core.config import Settings
from shorts.dashboard.runner import Runner, Task
from shorts.pipeline import STAGE_ORDER
from shorts.stages.reviewer import gate
from shorts.stages.scout import canonical_url_key

STATIC = Path(__file__).parent / "static"
URL_RE = re.compile(r"^https?://\S+$")

AGENTS = [
    {"id": "ingest", "name": "Ingest", "job": "Downloads the video and transcribes it with word timings"},
    {"id": "clip_selector", "name": "Clip Selector", "job": "Finds the strongest 15-60s moments and scores them"},
    {"id": "editor", "name": "Editor", "job": "Cuts, reframes to 9:16, burns in captions, levels audio"},
    {"id": "metadata", "name": "Metadata Writer", "job": "Writes the title, description and #Shorts hashtags"},
    {"id": "reviewer", "name": "Reviewer", "job": "Runs quality checks and holds clips for your approval"},
    {"id": "poster", "name": "Poster", "job": "Uploads approved Shorts to YouTube as private or scheduled"},
]


class NewJob(BaseModel):
    url: str = Field(..., max_length=2000)
    rights: Literal["own", "permission", "cc-by"]
    until: Literal["clip_selector", "editor", "metadata", "reviewer", "poster"] = "reviewer"


class RunRequest(BaseModel):
    stage: str | None = None
    force: bool = False
    until: str | None = "reviewer"


class ClipEdit(BaseModel):
    title: str | None = Field(None, max_length=100)
    description: str | None = Field(None, max_length=5000)


class RejectRequest(BaseModel):
    note: str = Field("rejected in dashboard", max_length=500)


def job_title(settings: Settings, location: str, job_id: int) -> str:
    """The source's title when Ingest saved one, else the file name or URL."""
    info = settings.job_dir(job_id) / "source_info.json"
    if info.exists():
        try:
            title = json.loads(info.read_text(encoding="utf-8")).get("title")
            if title:
                return str(title)
        except (OSError, ValueError):
            pass
    return Path(location).name if not location.startswith("http") else location


def words_path(settings: Settings, clip) -> Path:
    """The Editor's word timings for a clip, relative to the start of the finished Short."""
    return settings.job_dir(clip.job_id) / "work" / str(clip.id) / "words.json"


def caption_lines(settings: Settings, clip) -> list[dict]:
    """The burned-in caption lines (same grouping as the Editor uses), with start and end in seconds."""
    from shorts.stages.editor.captions import clean_word, group_words
    path = words_path(settings, clip)
    if not path.exists():
        return []
    words = json.loads(path.read_text(encoding="utf-8"))
    lines = group_words(words, settings.editor.captions.words_per_line)
    return [{"start": round(line[0]["start"], 2), "end": round(line[-1]["end"], 2),
             "text": " ".join(clean_word(w["word"]) for w in line)} for line in lines]


def to_srt(lines: list[dict]) -> str:
    from shorts.stages.ingest import fmt_srt_time
    return "\n".join(f"{i}\n{fmt_srt_time(l['start'])} --> {fmt_srt_time(l['end'])}\n{l['text']}\n"
                     for i, l in enumerate(lines, start=1))


def clip_signals(settings: Settings | None, clip) -> dict:
    """The Clip Selector's engagement signals (hook, curiosity, emotion, payoff, shareability) for a clip."""
    if settings is None:
        return {}
    path = settings.job_dir(clip.job_id) / "clips.json"
    try:
        for row in json.loads(path.read_text(encoding="utf-8")):
            if row.get("clip_id") == clip.id:
                return row.get("signals") or {}
    except (OSError, ValueError):
        pass
    return {}


def clip_dict(conn, clip, settings: Settings | None = None) -> dict:
    row = conn.execute("SELECT title_alternatives FROM clips WHERE id=?", (clip.id,)).fetchone()
    upload = conn.execute("SELECT video_id, url, status, privacy, publish_at FROM uploads WHERE clip_id=? ORDER BY id DESC LIMIT 1",
                          (clip.id,)).fetchone()
    return {
        "id": clip.id, "job_id": clip.job_id, "start_s": clip.start_s, "end_s": clip.end_s,
        "duration": round(clip.duration, 1), "score": clip.score, "reason": clip.reason, "hook_line": clip.hook_line,
        "selected_by": clip.selected_by, "title": clip.title, "description": clip.description,
        "hashtags": clip.hashtag_list, "title_alternatives": json.loads(row["title_alternatives"] or "[]") if row else [],
        "checks": clip.check_results, "status": clip.status, "review_note": clip.review_note,
        "video_url": f"/media/clips/{clip.id}/video" if clip.render_path else None,
        "thumb_url": f"/media/clips/{clip.id}/thumb" if clip.thumb_path else None,
        "upload": dict(upload) if upload else None,
        "has_captions": bool(settings and words_path(settings, clip).exists()),
        "signals": clip_signals(settings, clip),
    }


def analytics_view(settings: Settings) -> dict:
    """Rows for the dashboard's "What's working" panel."""
    from shorts.stages.analyst import live_uploads, report
    c = db.connect(settings.db_path)
    try:
        rows = report(c)
        keep = ("clip_id", "video_id", "url", "title", "duration_s", "views", "vs_median", "avg_view_pct",
                "avg_view_duration_s", "likes", "comments", "subs_gained", "performance", "clip_score", "snapshot_date")
        notes_path = settings.prompts_dir / "learned_notes.md"
        cfg = settings.analyst
        learned_at = int(db.get_meta(c, "learned_at_count", "0") or 0)
        return {"rows": [{k: r.get(k) for k in keep} for r in rows],
                "notes": notes_path.read_text(encoding="utf-8") if notes_path.exists() else "",
                "last_pull": db.get_meta(c, "last_pull"), "learned_on": db.get_meta(c, "learned_on"),
                "posted": len(live_uploads(c)), "next_lesson_in": max(0, learned_at + cfg.learn_every - len(rows)),
                "enabled": cfg.enabled, "signed_in": (settings.secrets_dir / "token.json").exists()}
    finally:
        c.close()


def create_app(settings: Settings, start_worker: bool = True) -> FastAPI:
    """The dashboard app. `start_worker=False` lets tests drive the runner themselves."""
    db.connect(settings.db_path).close()  # create and migrate once, before the worker and requests race to
    runner = Runner(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_worker:
            runner.start()
        yield
        runner.stop()

    app = FastAPI(title="Eddie the Editor", lifespan=lifespan)
    app.state.runner = runner
    app.state.settings = settings

    def conn():
        return db.connect(settings.db_path)

    def media_path(raw: str | None) -> Path:
        if not raw:
            raise HTTPException(404, "not rendered yet")
        path = Path(raw).resolve()
        if not path.is_relative_to(settings.data_dir.resolve()) or not path.exists():
            raise HTTPException(404, "file not found")
        return path

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict:
        p = settings.poster
        return {"mode": "live", "channel": settings.channel.name, "niche": settings.channel.niche,
                "poster": "dry run" if p.dry_run else f"live ({p.privacy})",
                "llm": bool(settings.anthropic_api_key) or settings.clip_selector.mode == "local" or settings.llm.provider == "claude_code",
                "youtube_signed_in": (settings.secrets_dir / "token.json").exists(),
                "auto_approve": settings.review.auto_approve, "agents": AGENTS, "stages": STAGE_ORDER}

    @app.get("/api/state")
    def state() -> dict:
        c = conn()
        try:
            jobs = []
            for j in reversed(db.list_jobs(c)):
                err = db.last_error(c, j.id) if j.status == "failed" else None
                jobs.append({"id": j.id, "status": j.status, "location": j.location, "source_type": j.source_type,
                             "title": job_title(settings, j.location, j.id), "rights": j.rights,
                             "created_at": j.created_at, "updated_at": j.updated_at,
                             "stages": db.stage_statuses(c, j.id),
                             "error": {"stage": err[0], "message": err[1], "hint": err[2]} if err else None,
                             "clips": [clip_dict(c, cl, settings) for cl in db.list_clips(c, j.id)]})
            from shorts.stages.poster import pacific_date
            used = db.quota_used(c, pacific_date())
            q = settings.poster.quota
            return {"jobs": jobs, "worker": runner.status(),
                    "quota": {"uploads_used": used["upload_calls"], "uploads_limit": settings.poster.daily_upload_limit,
                              "units_used": used["default"], "units_limit": q.default_units_per_day}}
        finally:
            c.close()

    @app.get("/api/analytics")
    def analytics() -> dict:
        """The Analyst's view: every posted Short with views, retention and score, plus what Eddie has learned."""
        return analytics_view(settings)

    @app.post("/api/analytics/pull")
    def analytics_pull() -> dict:
        """Pull today's numbers from YouTube now (and learn if it's time)."""
        from shorts.core.errors import ShortsError
        from shorts.stages.analyst import run_analyst
        c = conn()
        try:
            summary = run_analyst(settings, c)
        except ShortsError as exc:
            raise HTTPException(409, f"{exc.message} {exc.hint}".strip()) from exc
        finally:
            c.close()
        return {**analytics_view(settings), "summary": summary}

    @app.get("/api/activity")
    def activity(after: int = 0) -> list[dict]:
        return runner.feed.since(after)

    @app.post("/api/jobs")
    def new_job(body: NewJob) -> dict:
        url = body.url.strip()
        if not URL_RE.match(url):
            raise HTTPException(422, "Paste a full video link that starts with http:// or https://")
        key = canonical_url_key(url)
        c = conn()
        try:
            row = c.execute("SELECT id FROM jobs WHERE source_key=?", (key,)).fetchone()
            if row:
                job_id, created = int(row["id"]), False
            else:
                job_id, created = db.add_source_and_job(c, key, "dashboard", "url", url, body.rights), True
        finally:
            c.close()
        runner.submit(Task(job_id, until=body.until))
        return {"job_id": job_id, "created": created}

    @app.post("/api/jobs/{job_id}/run")
    def rerun(job_id: int, body: RunRequest) -> dict:
        if body.stage and body.stage not in STAGE_ORDER:
            raise HTTPException(422, f"stage must be one of {', '.join(STAGE_ORDER)}")
        c = conn()
        try:
            if db.get_job(c, job_id) is None:
                raise HTTPException(404, f"no job {job_id}")
        finally:
            c.close()
        runner.submit(Task(job_id, until=body.until, stage=body.stage, force=body.force))
        return {"queued": True}

    @app.get("/api/jobs/{job_id}/log", response_class=PlainTextResponse)
    def job_log_tail(job_id: int, lines: int = 200) -> str:
        path = settings.job_dir(job_id) / "job.log"
        if not path.exists():
            return ""
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])

    def get_clip_or_404(c, clip_id: int):
        clip = db.get_clip(c, clip_id)
        if clip is None:
            raise HTTPException(404, f"no clip {clip_id}")
        return clip

    @app.post("/api/clips/{clip_id}/approve")
    def approve(clip_id: int) -> dict:
        c = conn()
        try:
            get_clip_or_404(c, clip_id)
            gate.approve(c, clip_id, "approved in dashboard")
            runner.feed.add("reviewer", f"clip {clip_id} approved by you")
            return clip_dict(c, db.get_clip(c, clip_id), settings)
        finally:
            c.close()

    @app.post("/api/clips/{clip_id}/reject")
    def reject(clip_id: int, body: RejectRequest) -> dict:
        c = conn()
        try:
            get_clip_or_404(c, clip_id)
            gate.reject(c, clip_id, body.note)
            runner.feed.add("reviewer", f"clip {clip_id} rejected by you: {body.note}")
            return clip_dict(c, db.get_clip(c, clip_id), settings)
        finally:
            c.close()

    @app.patch("/api/clips/{clip_id}")
    def edit(clip_id: int, body: ClipEdit) -> dict:
        c = conn()
        try:
            get_clip_or_404(c, clip_id)
            gate.edit(c, clip_id, title=body.title, description=body.description)
            return clip_dict(c, db.get_clip(c, clip_id), settings)
        finally:
            c.close()

    @app.post("/api/clips/{clip_id}/post")
    def post(clip_id: int) -> dict:
        c = conn()
        try:
            clip = get_clip_or_404(c, clip_id)
            if clip.status != "approved":
                raise HTTPException(409, "Approve the clip before posting it.")
        finally:
            c.close()
        runner.submit(Task(clip.job_id, stage="poster"))
        return {"queued": True, "job_id": clip.job_id}

    @app.get("/api/clips/{clip_id}/captions")
    def captions(clip_id: int) -> dict:
        c = conn()
        try:
            clip = get_clip_or_404(c, clip_id)
        finally:
            c.close()
        lines = caption_lines(settings, clip)
        return {"lines": lines, "text": " ".join(l["text"] for l in lines)}

    @app.get("/media/clips/{clip_id}/captions.srt", response_class=PlainTextResponse)
    def captions_srt(clip_id: int) -> PlainTextResponse:
        c = conn()
        try:
            clip = get_clip_or_404(c, clip_id)
        finally:
            c.close()
        lines = caption_lines(settings, clip)
        if not lines:
            raise HTTPException(404, "no captions yet")
        return PlainTextResponse(to_srt(lines), headers={"Content-Disposition": f'attachment; filename="short-{clip_id}.srt"'})

    @app.get("/media/clips/{clip_id}/video")
    def clip_video(clip_id: int) -> FileResponse:
        c = conn()
        try:
            return FileResponse(media_path(get_clip_or_404(c, clip_id).render_path), media_type="video/mp4")
        finally:
            c.close()

    @app.get("/media/clips/{clip_id}/thumb")
    def clip_thumb(clip_id: int) -> FileResponse:
        c = conn()
        try:
            return FileResponse(media_path(get_clip_or_404(c, clip_id).thumb_path), media_type="image/jpeg")
        finally:
            c.close()

    return app
