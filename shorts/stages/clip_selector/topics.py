"""Step 1: list the distinct topics in each transcript chunk."""
from __future__ import annotations

from typing import Any

from shorts.stages.clip_selector.schemas import Topic


def chunk_srt(segments: list[dict[str, Any]], ids: list[int]) -> str:
    """SRT text for the segments in one chunk (times are absolute source times)."""
    from shorts.stages.ingest import to_srt
    wanted = set(ids)
    return to_srt([s for s in segments if s["id"] in wanted])


def find_topics(llm, chunk: dict[str, Any], srt: str, settings, job_id: int) -> list[Topic]:
    """Ask Claude for 2-6 topics covering the chunk."""
    return llm.call_json("topics", {
        "niche": settings.channel.niche,
        "chunk_start": round(chunk["start"], 1),
        "chunk_end": round(chunk["end"], 1),
        "transcript_srt": srt,
    }, list[Topic], job_id=job_id)
