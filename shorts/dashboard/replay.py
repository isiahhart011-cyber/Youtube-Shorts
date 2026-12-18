"""Export a finished job as a static "replay" bundle for the hosted Eddie page.

The bundle is the dashboard's index.html plus replay/replay.json, the rendered clips and thumbnails.
Opened without a server, index.html finds replay/replay.json and plays the real run back: the live activity
feed (from job.log), the agents and pipeline lanes lighting up stage by stage, then the real clips with captions.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from shorts.core.config import Settings

LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ (DEBUG|INFO|WARNING|ERROR|CRITICAL) shorts(?:\.([\w.]+))?: (.*)$")


def feed_from_log(log_path: Path, job_id: int) -> list[dict]:
    """INFO+ lines of job.log as activity-feed items, with seconds since the first line."""
    items: list[dict] = []
    t0 = None
    for raw in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LOG_LINE.match(raw)
        if not m:
            continue
        stamp, level, name, message = m.groups()
        if level == "DEBUG":
            continue
        at = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        t0 = t0 or at
        agent = (name or "eddie").split(".")[0]
        items.append({"t": (at - t0).total_seconds(), "at": at.isoformat() + "Z", "level": level,
                   "agent": agent, "job_id": job_id, "message": message})
    return items


def clean_feed(items: list[dict], root: str) -> list[dict]:
    """Turn a job.log built over several resumed runs into one clean pass through the pipeline.

    Starts at the last "running ingest", drops "already done, skipping" lines and repeated stage starts,
    and shows claude_code questions as "asking Claude" under the stage that asked.
    """
    starts = [i for i, f in enumerate(items) if f["agent"] == "pipeline" and f["message"].endswith("running ingest")]
    items = items[starts[-1]:] if starts else items
    out: list[dict] = []
    stage = None
    for f in items:
        msg = f["message"].replace(root.rstrip("/") + "/", "")
        m = re.search(r"running (\w+)$", msg)
        if f["agent"] == "pipeline" and m:
            if m.group(1) == stage:
                continue
            stage = m.group(1)
        elif "already done, skipping" in msg or (f["level"] == "ERROR" and "waiting for Claude Code" in msg):
            continue
        elif msg.startswith("waiting for Claude Code to answer"):
            name = re.sub(r"-[0-9a-f]+\.md$", "", msg.rsplit("/", 1)[-1])
            f = {**f, "agent": stage or "eddie"}
            msg = f"asking Claude: {name} (answered from your Claude plan, no API key)"
        out.append({**f, "message": msg})
    if out:
        t0 = out[0]["t"]
        for f in out:
            f["t"] = round(f["t"] - t0, 3)
    return out


def export_replay(settings: Settings, job_id: int, out: Path, source_title: str | None = None) -> Path:
    """Write the replay bundle for `job_id` into `out` and return the path of its index.html."""
    from fastapi.testclient import TestClient

    from shorts.dashboard.server import STATIC, create_app

    app = create_app(settings, start_worker=False)
    client = TestClient(app)
    health = client.get("/api/health").json()
    state = client.get("/api/state").json()
    job = next(j for j in state["jobs"] if j["id"] == job_id)
    if source_title:
        job["title"] = source_title

    media = out / "replay"
    if media.exists():
        shutil.rmtree(media)
    media.mkdir(parents=True)
    captions = {}
    for clip in job["clips"]:
        cid = clip["id"]
        if clip.get("video_url"):
            shutil.copyfile(_media_path(settings, clip, "render"), media / f"clip-{cid}.mp4")
            clip["video_url"] = f"replay/clip-{cid}.mp4"
        if clip.get("thumb_url"):
            shutil.copyfile(_media_path(settings, clip, "thumb"), media / f"clip-{cid}.jpg")
            clip["thumb_url"] = f"replay/clip-{cid}.jpg"
        cap = client.get(f"/api/clips/{cid}/captions").json()
        captions[str(cid)] = cap
        srt = client.get(f"/media/clips/{cid}/captions.srt")
        if srt.status_code == 200:
            (media / f"clip-{cid}.srt").write_text(srt.text, encoding="utf-8")

    feed = clean_feed(feed_from_log(settings.job_dir(job_id) / "job.log", job_id), str(settings.root))
    health.update({"mode": "replay", "poster": "dry run (replay)"})
    bundle = {"health": health, "job": job, "captions": captions, "feed": feed,
              "quota": state.get("quota", {}), "analytics": client.get("/api/analytics").json(), "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    (media / "replay.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=1), encoding="utf-8")
    index = out / "index.html"
    shutil.copyfile(STATIC / "index.html", index)
    return index


def _media_path(settings: Settings, clip: dict, kind: str) -> Path:
    from shorts.core import db
    conn = db.connect(settings.db_path)
    try:
        row = db.get_clip(conn, clip["id"])
        return Path(row.render_path if kind == "render" else row.thumb_path)
    finally:
        conn.close()
