"""Agent 5, Metadata Writer: title, description, hashtags and a thumbnail frame for each render."""
from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel

from shorts.core import db, ffmpeg
from shorts.core.models import Clip, Job
from shorts.core.stage import Stage, StageContext, read_json, write_json_atomic
from shorts.stages.score_text import clip_transcript


class Metadata(BaseModel):
    title: str
    description: str
    hashtags: list[str]
    title_alternatives: list[str] = []


def sanitize(meta: Metadata, extra: list[str] | None = None) -> Metadata:
    """Strip characters YouTube rejects, normalise hashtags and make sure #Shorts is present."""
    def clean(text: str) -> str:
        return text.replace("<", "").replace(">", "").strip()
    tags = []
    for tag in meta.hashtags:
        t = "#" + re.sub(r"[^\w]", "", tag.lstrip("#"))
        if len(t) > 1 and t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    if "#shorts" not in [t.lower() for t in tags]:
        tags.insert(0, "#Shorts")
    return Metadata(title=clean(meta.title), description=clean(meta.description), hashtags=tags,
                    title_alternatives=[clean(t) for t in meta.title_alternatives])


def validate(meta: Metadata) -> list[str]:
    """Rule violations (empty list when the metadata is publishable)."""
    errors = []
    if not 1 <= len(meta.title) <= 100:
        errors.append(f"title must be 1-100 characters (it is {len(meta.title)})")
    letters = [c for c in meta.title if c.isalpha()]
    if len(letters) >= 6 and all(c.isupper() for c in letters):
        errors.append("title must not be ALL CAPS")
    if any(ch in meta.title + meta.description for ch in "<>"):
        errors.append("title and description must not contain < or >")
    if len(meta.description) >= 5000:
        errors.append("description must be under 5,000 characters")
    if not meta.description.strip():
        errors.append("description must start with a one-line summary")
    if not 3 <= len(meta.hashtags) <= 5:
        errors.append(f"use 3 to 5 hashtags (got {len(meta.hashtags)})")
    if "#shorts" not in [h.lower() for h in meta.hashtags]:
        errors.append("hashtags must include #Shorts")
    return errors


def sharpness(gray) -> float:
    import cv2
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def pick_thumbnail_frame(frames: list, has_face: list[bool] | None = None) -> int:
    """Index of the best frame: sharpest, with a bonus for a visible face."""
    import cv2
    scores = []
    sharp = [sharpness(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)) if f is not None else -1.0 for f in frames]
    top = max(sharp) if sharp and max(sharp) > 0 else 1.0
    for i, s in enumerate(sharp):
        bonus = 0.5 if has_face and has_face[i] else 0.0
        scores.append(s / top + bonus if s >= 0 else -1)
    return max(range(len(scores)), key=lambda i: scores[i])


def make_thumbnail(render: Path, out: Path, root: Path) -> Path:
    """Sample 12 frames across the first half of the render and save the best as a JPEG."""
    import cv2
    from shorts.stages.editor.reframe import TRACK_SCORE, grab_frames, yunet_path
    duration = ffmpeg.probe(render, "metadata").duration
    times = [duration * 0.5 * (i + 0.5) / 12 for i in range(12)]
    frames = grab_frames(render, times, width=540)
    faces = [False] * len(frames)
    try:
        det = cv2.FaceDetectorYN.create(str(yunet_path(root)), "", (320, 320), TRACK_SCORE, 0.3, 5000)
        for i, f in enumerate(frames):
            if f is None:
                continue
            det.setInputSize((f.shape[1], f.shape[0]))
            _, found = det.detect(f)
            faces[i] = found is not None and len(found) > 0
    except Exception:  # noqa: BLE001 - thumbnails still work on sharpness alone
        pass
    best = pick_thumbnail_frame(frames, faces)
    ffmpeg.run(["-y", "-ss", f"{times[best]:.3f}", "-i", render, "-frames:v", "1", "-q:v", "2", out], "metadata")
    return out


class MetadataStage(Stage):
    name = "metadata"

    def run(self, job: Job, ctx: StageContext) -> None:
        folder = ctx.job_dir(job)
        segments = read_json(folder / "transcript.json")["segments"]
        clips = db.list_clips(ctx.conn, job.id, statuses=["rendered"] if not ctx.force else ["rendered", "described", "pending_review", "rejected_auto"])
        if not clips and not db.list_clips(ctx.conn, job.id, statuses=["described", "pending_review", "approved", "uploaded"]):
            raise self.fail(job, "No rendered clips to describe.", "Run the editor stage first.")
        for clip in clips:
            self.describe(job, ctx, clip, segments)

    def describe(self, job: Job, ctx: StageContext, clip: Clip, segments) -> None:
        s = ctx.settings
        llm = ctx.get_llm(job)
        variables = {
            "channel_name": s.channel.name, "niche": s.channel.niche, "tone": s.channel.tone,
            "extra_hashtags": ", ".join(s.metadata.extra_hashtags) or "(none)",
            "transcript": clip_transcript(segments, clip.start_s, clip.end_s),
            "reason": clip.reason, "hook_line": clip.hook_line, "retry_note": "",
        }
        meta = sanitize(llm.call_json("metadata", variables, Metadata, job_id=job.id))
        errors = validate(meta)
        if errors:
            variables["retry_note"] = "\nA previous draft broke these rules, fix them: " + "; ".join(errors)
            meta = sanitize(llm.call_json("metadata", variables, Metadata, job_id=job.id))
            errors = validate(meta)
            if errors:
                raise self.fail(job, f"Metadata for clip {clip.id} still breaks the rules: {'; '.join(errors)}",
                                "Edit it during `shorts review`, or rerun the metadata stage with --force.")
        render = Path(clip.render_path or "")
        thumb = render.with_name(f"{clip.id}_thumb.jpg")
        if render.exists() and (ctx.force or not thumb.exists()):
            make_thumbnail(render, thumb, s.root)
        db.update_clip(ctx.conn, clip.id, title=meta.title, description=meta.description, hashtags=json.dumps(meta.hashtags),
                       title_alternatives=json.dumps(meta.title_alternatives), thumb_path=str(thumb) if thumb.exists() else None,
                       status="described")
        write_json_atomic(render.with_name(f"{clip.id}_meta.json"), meta.model_dump())
        self.log.info("clip %s: %s", clip.id, meta.title)
