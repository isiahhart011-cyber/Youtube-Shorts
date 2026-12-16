"""Small transcript helpers shared by several agents."""
from __future__ import annotations

from typing import Any


def clip_transcript(segments: list[dict[str, Any]], start: float, end: float) -> str:
    """Transcript text of the segments overlapping [start, end]."""
    return " ".join(s["text"] for s in segments if s["end"] > start and s["start"] < end).strip()
