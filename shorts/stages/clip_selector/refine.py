"""Plain-code clip repair: snap to transcript segments, fix length, drop overlaps, apply the threshold.

The approach (cue snapping and min/max repair) follows autoclip (MIT, github.com/zhouxiaoka/autoclip).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Sequence

MAX_GAP_S = 1.5
OVERLAP_LIMIT = 0.3


@dataclass
class Candidate:
    """A proposed clip before it is stored."""

    start: float
    end: float
    score: float = 0.0
    reason: str = ""
    hook_line: str = ""
    title: str = ""
    selected_by: str = "llm"
    notes: list[str] = field(default_factory=list)
    signals: dict[str, float] = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return self.end - self.start


def snap(c: Candidate, segments: Sequence[dict[str, Any]], window: float) -> Candidate:
    """Move start to the nearest segment start and end to the nearest segment end, within `window` seconds."""
    if not segments:
        return c
    start, end = c.start, c.end
    best_start = min(segments, key=lambda s: abs(s["start"] - c.start))
    if abs(best_start["start"] - c.start) <= window:
        start = best_start["start"]
    ends = [s for s in segments if s["end"] > start]
    if ends:
        best_end = min(ends, key=lambda s: abs(s["end"] - c.end))
        if abs(best_end["end"] - c.end) <= window:
            end = best_end["end"]
    return replace(c, start=round(start, 3), end=round(end, 3))


def extend_short(c: Candidate, segments: Sequence[dict[str, Any]], min_s: float) -> Candidate | None:
    """Extend forward a segment at a time (gaps under 1.5 s) until min_s is reached; None if impossible."""
    if c.duration >= min_s:
        return c
    end = c.end
    following = [s for s in segments if s["end"] > end + 1e-6]
    following.sort(key=lambda s: s["start"])
    for seg in following:
        if seg["start"] - end > MAX_GAP_S:
            break
        end = seg["end"]
        if end - c.start >= min_s:
            return replace(c, end=round(end, 3))
    return None


def trim_long(c: Candidate, segments: Sequence[dict[str, Any]], max_s: float) -> Candidate | None:
    """Trim at the last segment end that fits within max_s; None if no segment end fits."""
    if c.duration <= max_s:
        return c
    limit = c.start + max_s
    ends = [s["end"] for s in segments if c.start < s["end"] <= limit + 1e-6]
    if not ends:
        return None
    return replace(c, end=round(max(ends), 3))


def overlap_fraction(a: Candidate, b: Candidate) -> float:
    """Overlap as a share of the shorter clip."""
    inter = max(0.0, min(a.end, b.end) - max(a.start, b.start))
    shorter = min(a.duration, b.duration)
    return inter / shorter if shorter > 0 else 0.0


def refine(candidates: Sequence[Candidate], segments: Sequence[dict[str, Any]], *, min_s: float, max_s: float,
           snap_window: float, min_score: float, max_clips: int) -> list[Candidate]:
    """Snap, repair length, drop overlaps and low scores; best first, at most max_clips."""
    repaired: list[Candidate] = []
    for c in candidates:
        if c.end <= c.start:
            continue
        r: Candidate | None = snap(c, segments, snap_window)
        r = extend_short(r, segments, min_s) if r else None
        r = trim_long(r, segments, max_s) if r else None
        if r is None or r.duration < min_s or r.duration > max_s + 1e-6:
            continue
        repaired.append(r)
    kept: list[Candidate] = []
    for c in sorted(repaired, key=lambda x: x.score, reverse=True):
        if c.score < min_score:
            continue
        if any(overlap_fraction(c, k) > OVERLAP_LIMIT for k in kept):
            continue
        kept.append(c)
        if len(kept) >= max_clips:
            break
    return kept
