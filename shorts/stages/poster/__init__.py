"""Agent 7, Poster: upload approved Shorts to YouTube as private or scheduled, within quota."""
from __future__ import annotations

import json
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from shorts.core import db
from shorts.core.config import PosterConfig, Settings
from shorts.core.errors import StageError
from shorts.core.logging import get_logger
from shorts.core.models import Clip, Job
from shorts.core.stage import Stage, StageContext

log = get_logger("poster")
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
#: everything `shorts auth youtube` asks for: uploading (Poster) and reading your channel's analytics (Analyst)
SCOPES = [UPLOAD_SCOPE, ANALYTICS_SCOPE]
PACIFIC = ZoneInfo("America/Los_Angeles")
CHUNK = 8 * 1024 * 1024
RETRY_STATUS = {500, 502, 503, 504}
STAGE = "poster"


# --- quota ---------------------------------------------------------------------

def pacific_date(now: datetime | None = None) -> str:
    """The quota day: YouTube resets quota at midnight Pacific time."""
    now = now or datetime.now(timezone.utc)
    return now.astimezone(PACIFIC).date().isoformat()


def quota_problem(used: dict[str, int], cfg: PosterConfig, with_thumbnail: bool) -> str | None:
    """Why the next upload would break a limit, or None when it fits."""
    q = cfg.quota
    if used["upload_calls"] + 1 > cfg.daily_upload_limit:
        return f"poster.daily_upload_limit ({cfg.daily_upload_limit}) reached today"
    if used["uploads"] + q.cost_videos_insert > q.upload_bucket_per_day:
        return f"YouTube upload bucket ({q.upload_bucket_per_day}/day) would be exceeded"
    if with_thumbnail and used["default"] + q.cost_thumbnail_set > q.default_units_per_day:
        return f"YouTube default quota ({q.default_units_per_day} units/day) would be exceeded by thumbnails.set"
    return None


# --- scheduling ------------------------------------------------------------------

def next_slot(now: datetime, slots: list[str], tz_name: str, taken: set[str], days_ahead: int = 30) -> str | None:
    """The next free publish slot as a UTC ISO 8601 string ('...Z'), or None when no slots are configured."""
    if not slots:
        return None
    tz = ZoneInfo(tz_name)
    local_now = now.astimezone(tz)
    for day in range(days_ahead):
        date = (local_now + timedelta(days=day)).date()
        for slot in sorted(slots):
            hh, mm = (int(x) for x in slot.split(":"))
            local = datetime(date.year, date.month, date.day, hh, mm, tzinfo=tz)
            if local <= local_now + timedelta(minutes=15):
                continue
            iso = local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if iso not in taken:
                return iso
    raise StageError(STAGE, None, f"No free publish slot in the next {days_ahead} days.", "Add more poster.schedule.slots.")


# --- request body ----------------------------------------------------------------

def build_body(clip: Clip, settings: Settings, publish_at: str | None) -> dict[str, Any]:
    """The videos.insert request body for a clip."""
    cfg = settings.poster
    tags = [h.lstrip("#") for h in clip.hashtag_list]
    description = (clip.description or "").strip()
    hashtags_line = " ".join(clip.hashtag_list)
    if hashtags_line and hashtags_line not in description:
        description = f"{description}\n\n{hashtags_line}".strip()
    status: dict[str, Any] = {
        "privacyStatus": "private" if publish_at else cfg.privacy,
        "selfDeclaredMadeForKids": cfg.made_for_kids,
        "containsSyntheticMedia": cfg.contains_synthetic_media,
    }
    if publish_at:
        status["publishAt"] = publish_at
    return {
        "snippet": {
            "title": (clip.title or "")[:100],
            "description": description[:4999],
            "tags": tags,
            "categoryId": cfg.category_id,
            "defaultLanguage": settings.channel.language,
            "defaultAudioLanguage": settings.channel.language,
        },
        "status": status,
    }


# --- auth ------------------------------------------------------------------------

def authorize(settings: Settings, interactive: bool = False, required: list[str] | None = None, stage: str = STAGE):
    """Google credentials from secrets/token.json, refreshing them; runs the browser flow when interactive.

    `required` lists the scopes the caller needs (default: uploading). A token saved before the Analyst existed
    only allows uploads; the Analyst then asks you to sign in again.
    """
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    required = required or [UPLOAD_SCOPE]
    secrets = settings.secrets_dir
    token = secrets / "token.json"
    client_secret = secrets / "client_secret.json"
    creds = None
    if token.exists():
        # No scopes argument: keep the scopes the token was granted, so refreshing never asks for more.
        creds = Credentials.from_authorized_user_file(str(token))
        if creds.scopes is not None and not creds.has_scopes(required):
            if not interactive:
                raise StageError(stage, None, "Your YouTube sign-in doesn't allow this yet (it was made before this feature).",
                                 "Run `uv run shorts auth youtube` again and tick every permission Google shows.")
            creds = None
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            token.write_text(creds.to_json(), encoding="utf-8")
            return creds
        except RefreshError as exc:
            if not interactive:
                raise StageError(stage, None, f"YouTube sign-in expired: {exc}",
                                 "Run `uv run shorts auth youtube` again. In Testing mode Google expires tokens after about 7 days.") from exc
    if not interactive:
        raise StageError(stage, None, "Not signed in to YouTube.", "Run `uv run shorts auth youtube` (README step 4).")
    if not client_secret.exists():
        raise StageError(stage, None, f"{client_secret} not found.", "Download your OAuth Desktop client JSON into secrets/ (README step 4).")
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES)
    creds = flow.run_local_server(port=0)
    secrets.mkdir(parents=True, exist_ok=True)
    token.write_text(creds.to_json(), encoding="utf-8")
    return creds


def youtube_client(settings: Settings):
    from googleapiclient.discovery import build
    return build("youtube", "v3", credentials=authorize(settings), cache_discovery=False)


def resumable_upload(request, max_retries: int = 5, sleep=time.sleep) -> dict[str, Any]:
    """Drive a resumable upload, retrying 5xx errors and dropped connections with backoff."""
    from googleapiclient.errors import HttpError
    response = None
    retry = 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                log.info("upload %d%%", int(status.progress() * 100))
        except HttpError as exc:
            if exc.resp.status not in RETRY_STATUS:
                raise
            error = exc
        except (ConnectionError, TimeoutError, OSError) as exc:
            error = exc
        else:
            continue
        retry += 1
        if retry > max_retries:
            raise StageError(STAGE, None, f"Upload kept failing: {error}", "Check your connection and rerun `shorts stage poster`.")
        wait = min(60, 2 ** retry) + random.random()
        log.warning("upload error (%s); retry %d in %.0fs", error, retry, wait)
        sleep(wait)
    return response


class PosterStage(Stage):
    name = "poster"
    skip_when_done = False  # always runs, to pick up newly approved clips

    def __init__(self, client_factory=None, now=None) -> None:
        self._client_factory = client_factory or youtube_client
        self._now = now or (lambda: datetime.now(timezone.utc))

    def run(self, job: Job, ctx: StageContext) -> None:
        clips = db.list_clips(ctx.conn, job.id, statuses=["approved"])
        if not clips:
            pending = db.list_clips(ctx.conn, job.id, statuses=["pending_review"])
            self.log.info("job %s: nothing approved to upload%s", job.id,
                          f" ({len(pending)} waiting for `shorts review`)" if pending else "")
            return
        youtube = None
        for clip in clips:
            youtube = self.post(job, ctx, clip, youtube)

    def post(self, job: Job, ctx: StageContext, clip: Clip, youtube):
        s = ctx.settings
        cfg = s.poster
        if clip.status != "approved":
            raise self.fail(job, f"Clip {clip.id} is not approved.")
        render = Path(clip.render_path or "")
        if not render.exists():
            raise self.fail(job, f"Render for clip {clip.id} is missing: {render}", "Rerun the editor stage with --force.")
        now = self._now()
        publish_at = next_slot(now, cfg.schedule.slots, cfg.schedule.timezone, db.taken_publish_slots(ctx.conn))
        body = build_body(clip, s, publish_at)
        if cfg.dry_run:
            self.log.info("DRY RUN clip %s: would upload %s with body:\n%s", clip.id, render, json.dumps(body, indent=2))
            db.add_upload(ctx.conn, clip.id, None, None, body["status"]["privacyStatus"], publish_at, "dry_run")
            return youtube
        today = pacific_date(now)
        problem = quota_problem(db.quota_used(ctx.conn, today), cfg, cfg.set_thumbnail and bool(clip.thumb_path))
        if problem:
            raise self.fail(job, f"Not uploading clip {clip.id}: {problem}.", "Wait for the Pacific-midnight reset (`shorts quota`).")
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload
        youtube = youtube or self._client_factory(s)
        request = youtube.videos().insert(part="snippet,status", body=body,
                                          media_body=MediaFileUpload(str(render), chunksize=CHUNK, resumable=True, mimetype="video/mp4"))
        db.record_quota(ctx.conn, today, "uploads", "videos.insert", cfg.quota.cost_videos_insert)
        try:
            response = resumable_upload(request)
        except HttpError as exc:
            db.add_upload(ctx.conn, clip.id, None, None, body["status"]["privacyStatus"], publish_at, "failed", str(exc))
            hint = "Quota exceeded; wait for the reset." if "quota" in str(exc).lower() else "Check the error above and your OAuth setup."
            raise self.fail(job, f"YouTube rejected the upload of clip {clip.id}: {exc}", hint) from exc
        video_id = response["id"]
        url = f"https://youtube.com/shorts/{video_id}"
        if cfg.set_thumbnail and clip.thumb_path and Path(clip.thumb_path).exists():
            try:
                db.record_quota(ctx.conn, today, "default", "thumbnails.set", cfg.quota.cost_thumbnail_set)
                youtube.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(clip.thumb_path, mimetype="image/jpeg")).execute()
            except HttpError as exc:
                self.log.warning("thumbnail not set for %s: %s", video_id, exc)
        db.add_upload(ctx.conn, clip.id, video_id, url, body["status"]["privacyStatus"], publish_at, "uploaded")
        db.update_clip(ctx.conn, clip.id, status="uploaded")
        self.log.info("clip %s uploaded: %s (%s%s)", clip.id, url, body["status"]["privacyStatus"],
                      f", publishes {publish_at}" if publish_at else "")
        return youtube
