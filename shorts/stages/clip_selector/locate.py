"""Step 2: exact start and end times for each topic, from the chunk's SRT."""
from __future__ import annotations

from typing import Any

from shorts.stages.clip_selector.schemas import LocatedTopic, Topic


def locate_topics(llm, topics: list[Topic], srt: str, chunk: dict[str, Any], settings, job_id: int) -> list[LocatedTopic]:
    """Ask Claude to place each topic precisely on sentence boundaries."""
    if not topics:
        return []
    return llm.call_json("locate", {
        "min_seconds": settings.clip.min_seconds,
        "max_seconds": settings.clip.max_seconds,
        "chunk_end": round(chunk["end"], 1),
        "topics": [t.model_dump() for t in topics],
        "transcript_srt": srt,
    }, list[LocatedTopic], job_id=job_id)
