"""Agent 4, Editor: turn each selected clip into a finished 1080x1920 Short.

Reframing and loudness code is adapted from autoclip (MIT); see reframe.py and audio.py.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from shorts.core import db, ffmpeg
from shorts.core.models import Clip, Job
from shorts.core.stage import Stage, StageContext, atomic_path, read_json, write_json_atomic
from shorts.stages.editor import audio, captions, cut, reframe, render

RENDERABLE = ("selected", "rendered")


def check_render(path: Path, min_s: float, max_s: float = 60.0) -> list[str]:
    """Problems with a finished render (empty list when it's fine)."""
    info = ffmpeg.probe(path, "editor")
    problems = []
    if (info.width, info.height) != (1080, 1920):
        problems.append(f"size is {info.width}x{info.height}, expected 1080x1920")
    if info.duration > max_s + 0.05:
        problems.append(f"duration {info.duration:.1f}s is over {max_s}s")
    if info.duration < min_s - 0.5:
        problems.append(f"duration {info.duration:.1f}s is under {min_s}s")
    if not info.has_audio:
        problems.append("no audio track")
    return problems


class EditorStage(Stage):
    name = "editor"

    def run(self, job: Job, ctx: StageContext) -> None:
        folder = ctx.job_dir(job)
        sources = [p for p in folder.glob("source.*") if p.suffix in (".mp4", ".mov", ".mkv", ".webm") and ".tmp" not in p.name]
        if not sources:
            raise self.fail(job, "No source video in the job folder.", "Run the ingest stage first.")
        clips = db.list_clips(ctx.conn, job.id)
        if not clips:
            raise self.fail(job, "No clips were selected for this job.", "Run the clip_selector stage first.")
        segments = read_json(folder / "transcript.json")["segments"]
        for clip in clips:
            if clip.status not in RENDERABLE and not ctx.force:
                continue
            out = folder / "renders" / f"{clip.id}.mp4"
            if out.exists() and not ctx.force:
                self.log.info("clip %s already rendered, skipping", clip.id)
                if clip.status == "selected":
                    db.update_clip(ctx.conn, clip.id, status="rendered", render_path=str(out))
                continue
            self.render_clip(job, ctx, clip, sources[0], segments, out)

    def render_clip(self, job: Job, ctx: StageContext, clip: Clip, source: Path, segments, out: Path) -> None:
        s = ctx.settings
        cfg = s.editor
        work = ctx.job_dir(job) / "work" / str(clip.id)
        work.mkdir(parents=True, exist_ok=True)
        self.log.info("clip %s: cutting %.1f-%.1fs", clip.id, clip.start_s, clip.end_s)

        cut_path = work / "cut.mp4"
        with atomic_path(cut_path) as tmp:
            words = cut.cut_clip(source, tmp, clip.start_s, clip.end_s, segments, fps=cfg.fps, trim_silences=cfg.trim_silences,
                                 max_pause=cfg.max_pause_s, max_length=s.clip.max_seconds, job_id=job.id)
        write_json_atomic(work / "words.json", words)
        info = ffmpeg.probe(cut_path, self.name, job.id)

        if cfg.reframe_mode == "center":
            plan = [reframe.CropPoint(0.0, 0.5)]
        else:
            try:
                plan = reframe.build_plan(cut_path, info.duration, info.width, info.height, s.root, cfg.scene_threshold)
            except Exception as exc:  # noqa: BLE001 - face tracking is best effort; fall back to centre
                self.log.warning("clip %s: face tracking failed (%s); using a centre crop", clip.id, exc)
                plan = [reframe.CropPoint(0.0, 0.5)]
        write_json_atomic(work / "crop_plan.json", [asdict(p) for p in plan])

        fonts_dir = s.root / "assets" / "fonts"
        has_fonts = any(fonts_dir.glob("*.ttf")) or any(fonts_dir.glob("*.otf"))
        ass_path = work / "captions.ass"
        captions.build_ass(words, cfg.captions, ass_path, hook_text=clip.hook_line if cfg.hook_text else "",
                           hook_seconds=cfg.hook_seconds)

        measured = audio.measure(cut_path, cfg.target_lufs, cfg.true_peak_db, self.name, job.id)
        music = audio.pick_music(s.root / "assets" / "music", clip.id) if cfg.music else None

        out.parent.mkdir(parents=True, exist_ok=True)
        with atomic_path(out) as tmp:
            command = render.render(cut_path, ass_path, tmp, plan, cfg, measured, fonts_dir if has_fonts else None, music, job.id)
            command = [str(out.resolve()) if c == str(tmp.resolve()) else c for c in command]
            problems = check_render(tmp, s.clip.min_seconds, s.clip.max_seconds)
            if problems:
                raise self.fail(job, f"Render of clip {clip.id} failed checks: {'; '.join(problems)}",
                                "Check the source video and clip times; rerun with -v to see the FFmpeg command.")
        write_json_atomic(out.with_suffix(".json"), {
            "clip_id": clip.id, "command": command, "crop_plan": [asdict(p) for p in plan], "loudness_measured": measured,
            "music": str(music) if music else None, "editor": cfg.model_dump(),
        })
        db.update_clip(ctx.conn, clip.id, status="rendered", render_path=str(out))
        self.log.info("clip %s: rendered %s", clip.id, out)
