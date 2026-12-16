"""Agent 1, Scout: find new source videos from allowed sources and create one job per new video."""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from shorts.core import db
from shorts.core.config import Settings, SourceConfig
from shorts.core.errors import StageError
from shorts.core.logging import get_logger

log = get_logger("scout")
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}
STAGE = "scout"


@dataclass
class Found:
    """One video a source offers."""

    key: str
    location: str
    title: str | None = None


def local_key(path: Path) -> str:
    """Stable key for a local file: SHA-256 of its first 10 MB plus its size."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        h.update(f.read(10 * 1024 * 1024))
    return f"file:{h.hexdigest()}:{path.stat().st_size}"


def is_settled(path: Path, settle_seconds: float, _sleep=time.sleep) -> bool:
    """True when the file size stays the same for `settle_seconds` (not still being copied)."""
    if settle_seconds <= 0:
        return True
    before = path.stat().st_size
    _sleep(settle_seconds)
    return path.exists() and path.stat().st_size == before


def scan_local_folder(source: SourceConfig, settings: Settings, _sleep=time.sleep) -> list[Found]:
    folder = settings.resolve(source.path or "data/inbox")
    folder.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
    found = []
    for path in files:
        if not is_settled(path, settings.scout.settle_seconds, _sleep):
            log.info("skipping %s: still being written", path.name)
            continue
        found.append(Found(local_key(path), str(path.resolve()), path.stem))
    return found


def canonical_url_key(url: str) -> str:
    """A stable key for a URL: the YouTube video id when there is one, else the URL itself."""
    import re
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/live/|/embed/)([A-Za-z0-9_-]{11})", url)
    return f"youtube:{m.group(1)}" if m else f"url:{url.strip()}"


def scan_url_list(source: SourceConfig, settings: Settings) -> list[Found]:
    path = settings.resolve(source.path or "data/urls.txt")
    if not path.exists():
        raise StageError(STAGE, None, f"URL list {path} does not exist.", f"Create it with one URL per line, or remove source '{source.name}'.")
    urls = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]
    return [Found(canonical_url_key(u), u) for u in urls]


def run_yt_dlp_listing(url: str) -> str:
    """Raw `yt-dlp --flat-playlist --dump-json` output for a channel or playlist."""
    proc = subprocess.run(["yt-dlp", "--flat-playlist", "--dump-json", url], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise StageError(STAGE, None, f"yt-dlp could not list {url}: {proc.stderr.strip()[-500:]}",
                         "Check the URL, and update yt-dlp with `uv sync --upgrade-package yt-dlp`.")
    return proc.stdout


def parse_channel_listing(raw: str, source: SourceConfig) -> list[Found]:
    """Filter a yt-dlp flat listing by duration, publish date and max_new_per_run."""
    found = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        vid = item.get("id")
        if not vid:
            continue
        duration = item.get("duration")
        if source.min_duration_s and duration is not None and duration < source.min_duration_s:
            continue
        if source.max_duration_s and duration is not None and duration > source.max_duration_s:
            continue
        if source.published_after:
            stamp = item.get("timestamp") or item.get("release_timestamp")
            upload_date = item.get("upload_date")
            published: date | None = None
            if stamp:
                published = date.fromtimestamp(int(stamp))
            elif upload_date:
                published = date(int(upload_date[:4]), int(upload_date[4:6]), int(upload_date[6:8]))
            if published and published < source.published_after:
                continue
        url = item.get("url") or f"https://www.youtube.com/watch?v={vid}"
        if not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={vid}"
        found.append(Found(f"youtube:{vid}", url, item.get("title")))
    return found


def scan_youtube_channel(source: SourceConfig, settings: Settings, lister=run_yt_dlp_listing) -> list[Found]:
    if not source.url:
        raise StageError(STAGE, None, f"Source '{source.name}' has no url.", "Add url: to the youtube_channel source in config.yaml.")
    return parse_channel_listing(lister(source.url), source)


def run_scout(settings: Settings, conn, _sleep=time.sleep, lister=run_yt_dlp_listing) -> list[int]:
    """Scan every configured source and create jobs for new videos. Returns the new job ids."""
    new_jobs: list[int] = []
    limit = settings.scout.max_new_jobs_per_run
    for source in settings.sources:
        if not source.rights:
            raise StageError(STAGE, None, f"Source '{source.name}' has no rights value; refusing to use it.",
                             "Add rights: own | permission | cc-by to it in config/config.yaml.")
        if source.type == "local_folder":
            items = scan_local_folder(source, settings, _sleep)
        elif source.type == "url_list":
            items = scan_url_list(source, settings)
        else:
            items = scan_youtube_channel(source, settings, lister)
        per_source = source.max_new_per_run or limit
        added_here = 0
        for item in items:
            if len(new_jobs) >= limit or added_here >= per_source:
                break
            if db.source_seen(conn, item.key):
                continue
            source_type = "local" if source.type == "local_folder" else "url"
            job_id = db.add_source_and_job(conn, item.key, source.name, source_type, item.location, source.rights)
            log.info("new job %s from %s: %s", job_id, source.name, item.title or item.location)
            new_jobs.append(job_id)
            added_here += 1
    # TODO(later): podcast RSS feeds with video enclosures, cloud buckets,
    # and an optional LLM relevance filter on titles/descriptions against channel.niche.
    if not new_jobs:
        log.info("scout: no new videos")
    return new_jobs
