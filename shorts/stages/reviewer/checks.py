"""Automated quality checks on a rendered clip (no LLM)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from shorts.core import ffmpeg
from shorts.core.models import Clip
from shorts.stages.editor.audio import parse_loudnorm
from shorts.stages.editor.captions import caption_coverage
from shorts.stages.metadata import Metadata, validate

EDGE_TOLERANCE = 0.25


def result(ok: bool, detail: str = "") -> dict[str, Any]:
    return {"ok": ok, "detail": detail}


def check_file(path: Path, min_s: float, max_s: float) -> dict[str, Any]:
    info = ffmpeg.probe(path, "reviewer")
    problems = []
    if (info.width, info.height) != (1080, 1920):
        problems.append(f"{info.width}x{info.height} instead of 1080x1920")
    if not min_s - 0.5 <= info.duration <= max_s + 0.05:
        problems.append(f"{info.duration:.1f}s is outside {min_s:g}-{max_s:g}s")
    if not info.has_audio:
        problems.append("no audio")
    return result(not problems, "; ".join(problems) or f"{info.duration:.1f}s, 1080x1920, audio present")


def check_loudness(path: Path, target: float, tolerance: float = 2.0) -> dict[str, Any]:
    proc = ffmpeg.run(["-nostats", "-i", path, "-map", "0:a:0", "-af", "loudnorm=print_format=json", "-f", "null", "-"], "reviewer")
    measured = parse_loudnorm(ffmpeg.stderr_text(proc))
    if not measured:
        return result(False, "could not measure loudness (silent audio?)")
    lufs = measured["input_i"]
    return result(abs(lufs - target) <= tolerance, f"{lufs:.1f} LUFS (target {target:g} ±{tolerance:g})")


def parse_black_freeze(stderr: str) -> tuple[list[float], list[float]]:
    """Durations of black and frozen stretches reported by blackdetect / freezedetect."""
    black = [float(x) for x in re.findall(r"black_duration:\s*([\d.]+)", stderr)]
    freeze = [float(x) for x in re.findall(r"freeze_duration:\s*([\d.]+)", stderr)]
    return black, freeze


def check_black_frozen(path: Path, max_black: float = 1.0, max_freeze: float = 3.0) -> dict[str, Any]:
    proc = ffmpeg.run(["-nostats", "-i", path, "-an", "-vf", "blackdetect=d=0.5:pix_th=0.10,freezedetect=n=0.003:d=2",
                       "-f", "null", "-"], "reviewer")
    black, freeze = parse_black_freeze(ffmpeg.stderr_text(proc))
    problems = []
    if any(b > max_black for b in black):
        problems.append(f"black stretch of {max(black):.1f}s")
    if any(f > max_freeze for f in freeze):
        problems.append(f"frozen picture for {max(freeze):.1f}s")
    return result(not problems, "; ".join(problems) or "no long black or frozen stretch")


def check_captions(ass_path: Path, words_path: Path, minimum: float = 0.9) -> dict[str, Any]:
    if not ass_path.exists() or not words_path.exists():
        return result(False, "caption files missing")
    words = json.loads(words_path.read_text(encoding="utf-8"))
    cov = caption_coverage(ass_path, words)
    return result(cov >= minimum, f"captions cover {cov:.0%} of spoken words")


def check_edges(clip: Clip, segments: list[dict[str, Any]], tol: float = EDGE_TOLERANCE) -> dict[str, Any]:
    starts_ok = any(abs(s["start"] - clip.start_s) <= tol for s in segments)
    ends_ok = any(abs(s["end"] - clip.end_s) <= tol for s in segments)
    problems = ([] if starts_ok else ["starts mid-sentence"]) + ([] if ends_ok else ["ends mid-sentence"])
    return result(not problems, "; ".join(problems) or "starts and ends on sentence boundaries")


def check_metadata(clip: Clip) -> dict[str, Any]:
    if not clip.title:
        return result(False, "no metadata yet")
    errors = validate(Metadata(title=clip.title, description=clip.description or "", hashtags=clip.hashtag_list))
    return result(not errors, "; ".join(errors) or "title, description and hashtags pass")


def check_duplicates(clip: Clip, others: list[Clip], limit: float = 0.5) -> dict[str, Any]:
    for o in others:
        if o.id == clip.id or o.job_id != clip.job_id or o.status not in ("approved", "uploaded"):
            continue
        inter = max(0.0, min(o.end_s, clip.end_s) - max(o.start_s, clip.start_s))
        shorter = min(o.duration, clip.duration)
        if shorter > 0 and inter / shorter > limit:
            return result(False, f"overlaps clip {o.id} ({o.status}) by {inter / shorter:.0%}")
    return result(True, "no overlapping approved clip")


def run_all(clip: Clip, job_dir: Path, segments: list[dict[str, Any]], others: list[Clip], *, min_s: float, max_s: float,
            target_lufs: float) -> dict[str, dict[str, Any]]:
    """Every automated check for one clip."""
    render = Path(clip.render_path or "")
    work = job_dir / "work" / str(clip.id)
    if not render.exists():
        return {"file": result(False, "render missing")}
    return {
        "file": check_file(render, min_s, max_s),
        "loudness": check_loudness(render, target_lufs),
        "black_frozen": check_black_frozen(render),
        "captions": check_captions(work / "captions.ass", work / "words.json"),
        "edges": check_edges(clip, segments),
        "metadata": check_metadata(clip),
        "duplicates": check_duplicates(clip, others),
    }
