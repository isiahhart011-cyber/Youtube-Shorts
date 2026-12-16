import json
from datetime import datetime, timezone

import pytest

from shorts.core import db
from shorts.core.errors import StageError
from shorts.stages.poster import PosterStage, build_body, next_slot, pacific_date, quota_problem
from tests.test_metadata_reviewer import clip


def test_body(settings):
    body = build_body(clip(), settings, None)
    assert body["snippet"]["title"] == "Why habits beat willpower"
    assert body["snippet"]["description"].endswith("#Shorts #habits #health")
    assert body["snippet"]["tags"] == ["Shorts", "habits", "health"]
    assert body["snippet"]["categoryId"] == "22"
    assert body["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": False}


def test_scheduled_body_is_private_with_publish_at(settings):
    settings.poster.privacy = "public"
    body = build_body(clip(), settings, "2026-12-17T14:00:00Z")
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["publishAt"] == "2026-12-17T14:00:00Z"


def test_next_slot_skips_taken_and_past():
    now = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)  # 10:00 in New York
    slots = ["09:00", "17:00"]
    first = next_slot(now, slots, "America/New_York", set())
    assert first == "2026-12-16T22:00:00Z"  # 17:00 EST today
    second = next_slot(now, slots, "America/New_York", {first})
    assert second == "2026-12-17T14:00:00Z"  # 09:00 EST tomorrow
    assert next_slot(now, [], "America/New_York", set()) is None


def test_pacific_midnight_boundary(conn, settings):
    before = datetime(2026, 12, 17, 7, 59, tzinfo=timezone.utc)  # 23:59 Pacific on the 16th
    after = datetime(2026, 12, 17, 8, 1, tzinfo=timezone.utc)    # 00:01 Pacific on the 17th
    assert pacific_date(before) == "2026-12-16" and pacific_date(after) == "2026-12-17"
    settings.poster.daily_upload_limit = 2
    for _ in range(2):
        db.record_quota(conn, pacific_date(before), "uploads", "videos.insert", 1)
    assert "daily_upload_limit" in quota_problem(db.quota_used(conn, pacific_date(before)), settings.poster, False)
    assert quota_problem(db.quota_used(conn, pacific_date(after)), settings.poster, False) is None


def test_quota_google_limits(settings):
    cfg = settings.poster
    used = {"uploads": 100, "default": 0, "upload_calls": 0}
    cfg.daily_upload_limit = 1000
    assert "upload bucket" in quota_problem(used, cfg, False)
    used = {"uploads": 0, "default": 9990, "upload_calls": 0}
    assert quota_problem(used, cfg, False) is None
    assert "thumbnails.set" in quota_problem(used, cfg, True)


def approved_clip(conn, settings, tmp_path):
    job_id = db.add_source_and_job(conn, "k", "inbox", "local", "/x.mp4", "own")
    render = tmp_path / "r.mp4"
    render.write_bytes(b"fake")
    cid = db.add_clip(conn, job_id, 0, 20, 0.9, "r", "h", "llm")
    db.update_clip(conn, cid, title="T title", description="D", hashtags=json.dumps(["#Shorts", "#a", "#b"]),
                   render_path=str(render), status="approved")
    return db.get_job(conn, job_id), cid


def test_dry_run_uploads_nothing(ctx, conn, settings, tmp_path):
    job, cid = approved_clip(conn, settings, tmp_path)
    called = []
    PosterStage(client_factory=lambda s: called.append(1)).run(job, ctx)
    assert not called
    row = conn.execute("SELECT status FROM uploads WHERE clip_id=?", (cid,)).fetchone()
    assert row["status"] == "dry_run"
    assert db.get_clip(conn, cid).status == "approved"


class FakeInsert:
    def __init__(self, log):
        self.log = log

    def next_chunk(self):
        return None, {"id": "VID123"}


class FakeYouTube:
    def __init__(self):
        self.bodies = []

    def videos(self):
        return self

    def insert(self, part, body, media_body):
        self.bodies.append(body)
        return FakeInsert(self.bodies)


def test_live_upload_with_mocked_client(ctx, conn, settings, tmp_path):
    settings.poster.dry_run = False
    settings.poster.schedule.slots = ["09:00"]
    job, cid = approved_clip(conn, settings, tmp_path)
    yt = FakeYouTube()
    now = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
    PosterStage(client_factory=lambda s: yt, now=lambda: now).run(job, ctx)
    assert yt.bodies[0]["status"]["publishAt"] == "2026-12-17T14:00:00Z"
    up = conn.execute("SELECT * FROM uploads WHERE clip_id=?", (cid,)).fetchone()
    assert up["video_id"] == "VID123" and up["url"] == "https://youtube.com/shorts/VID123"
    assert db.get_clip(conn, cid).status == "uploaded"
    assert db.quota_used(conn, pacific_date(now))["upload_calls"] == 1


def test_upload_refused_over_limit(ctx, conn, settings, tmp_path):
    settings.poster.dry_run = False
    settings.poster.daily_upload_limit = 0
    job, _ = approved_clip(conn, settings, tmp_path)
    with pytest.raises(StageError, match="daily_upload_limit"):
        PosterStage(client_factory=lambda s: FakeYouTube()).run(job, ctx)
