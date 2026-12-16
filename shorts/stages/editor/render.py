"""Final render: crop plan + scale + burned captions + loudness, one FFmpeg pass, 1080x1920 H.264."""
from __future__ import annotations

import os
from pathlib import Path

from shorts.core import ffmpeg
from shorts.core.config import EditorConfig
from shorts.stages.editor.audio import loudnorm_filter, music_mix_filter
from shorts.stages.editor.reframe import CropPoint, crop_expression

OUT_W, OUT_H = 1080, 1920


def filter_escape(path: str) -> str:
    """Escape a path for use as an FFmpeg filter option value."""
    return path.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def build_filtergraph(plan: list[CropPoint], ass_name: str, fonts_dir: str | None, audio_filter: str,
                      fps: int, music: bool, music_volume: float) -> str:
    """The -filter_complex string; inputs are [0] the cut clip and optionally [1] music."""
    expr = crop_expression(plan)
    subs = f"ass={filter_escape(ass_name)}"
    if fonts_dir:
        subs += f":fontsdir={filter_escape(fonts_dir)}"
    video = (f"[0:v]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,"
             f"crop={OUT_W}:{OUT_H}:x='(iw-ow)*({expr})':y=(ih-oh)/2,setsar=1,fps={fps},{subs},format=yuv420p[vout]")
    if music:
        audio = f"[0:a]{audio_filter}[speech];" + music_mix_filter("speech", "1:a", music_volume)
    else:
        audio = f"[0:a]{audio_filter}[aout]"
    return f"{video};{audio}"


def render(cut: Path, ass: Path, out: Path, plan: list[CropPoint], cfg: EditorConfig, measured: dict | None,
           fonts_dir: Path | None, music: Path | None, job_id: int | None = None) -> list[str]:
    """Render the final Short. Runs FFmpeg inside the caption file's folder so the ass path needs no escaping."""
    work = ass.parent
    fonts_rel = os.path.relpath(fonts_dir, work) if fonts_dir else None
    graph = build_filtergraph(plan, ass.name, fonts_rel, loudnorm_filter(measured, cfg.target_lufs, cfg.true_peak_db),
                              cfg.fps, music is not None, cfg.music_volume)
    args = ["-y", "-i", str(cut.resolve())]
    if music is not None:
        args += ["-stream_loop", "-1", "-i", str(music.resolve())]
    args += ["-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
             "-c:v", "libx264", "-crf", str(cfg.crf), "-preset", cfg.preset, "-pix_fmt", "yuv420p", "-r", str(cfg.fps),
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", "-shortest", str(out.resolve())]
    ffmpeg.run(args, "editor", job_id, cwd=work)
    return ["ffmpeg", *args]
