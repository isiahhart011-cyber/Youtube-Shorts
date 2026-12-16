"""Frame-accurate cut with optional silence trimming, plus re-timed word list for captions."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from shorts.core import ffmpeg

PRE_ROLL = 0.1
POST_ROLL = 0.2
AIR = 0.15


def clip_words(segments: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    """Words inside [start, end], with times relative to `start`."""
    words = []
    for seg in segments:
        if seg["end"] < start or seg["start"] > end:
            continue
        for w in seg.get("words") or []:
            if w["start"] >= start - 0.05 and w["end"] <= end + 0.05:
                words.append({"start": round(max(0.0, w["start"] - start), 3), "end": round(w["end"] - start, 3), "word": w["word"]})
    return words


def keep_ranges(words: list[dict[str, Any]], length: float, max_pause: float, air: float = AIR) -> list[tuple[float, float]]:
    """Ranges to keep when removing pauses longer than max_pause, leaving `air` either side of speech."""
    if not words:
        return [(0.0, length)]
    ranges: list[tuple[float, float]] = []
    cur_start = 0.0
    for prev, nxt in zip(words, words[1:]):
        gap = nxt["start"] - prev["end"]
        if gap > max_pause:
            ranges.append((cur_start, min(length, prev["end"] + air)))
            cur_start = max(0.0, nxt["start"] - air)
    ranges.append((cur_start, length))
    return [(round(a, 3), round(b, 3)) for a, b in ranges if b - a > 0.05]


def retime(words: list[dict[str, Any]], ranges: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """Map word times onto the trimmed timeline."""
    out = []
    for w in words:
        removed = 0.0
        inside = False
        for i, (a, b) in enumerate(ranges):
            prev_end = ranges[i - 1][1] if i else 0.0
            removed += max(0.0, a - prev_end)
            if a - 1e-6 <= w["start"] <= b + 1e-6:
                inside = True
                break
        if inside:
            out.append({**w, "start": round(w["start"] - removed, 3), "end": round(w["end"] - removed, 3)})
    return out


def cut_clip(source: Path, out: Path, start: float, end: float, segments: list[dict[str, Any]], *, fps: int,
             trim_silences: bool, max_pause: float, max_length: float = 60.0,
             job_id: int | None = None) -> list[dict[str, Any]]:
    """Cut [start-0.1, end+0.2] from the source (re-encoded) and return the re-timed words."""
    a = max(0.0, start - PRE_ROLL)
    length = min((end + POST_ROLL) - a, max_length - 0.05)
    words = clip_words(segments, a, end + POST_ROLL)
    ranges = keep_ranges(words, length, max_pause) if trim_silences else [(0.0, length)]
    args = ["-y", "-ss", f"{a:.3f}", "-t", f"{length:.3f}", "-i", source]
    if len(ranges) > 1:
        expr = "+".join(f"between(t,{x},{y})" for x, y in ranges)
        args += ["-vf", f"fps={fps},select='{expr}',setpts=N/FRAME_RATE/TB",
                 "-af", f"aselect='{expr}',asetpts=N/SR/TB"]
        words = retime(words, ranges)
    else:
        args += ["-vf", f"fps={fps}"]
    args += ["-c:v", "libx264", "-crf", "16", "-preset", "veryfast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "256k", "-ar", "48000", out]
    ffmpeg.run(args, "editor", job_id)
    return words
