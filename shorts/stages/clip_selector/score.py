"""Step 3: score located candidates 0-1 with a reason and a hook line."""
from __future__ import annotations

from typing import Any

from shorts.stages.clip_selector.refine import Candidate
from shorts.stages.clip_selector.schemas import LocatedTopic, ScoredClip

BATCH = 8


def clip_text(segments: list[dict[str, Any]], start: float, end: float) -> str:
    """Transcript text between two times."""
    return " ".join(s["text"] for s in segments if s["end"] > start and s["start"] < end).strip()


def score_candidates(llm, located: list[LocatedTopic], segments: list[dict[str, Any]], settings, job_id: int,
                     analytics_bonus: float = 0.0) -> list[Candidate]:
    """Score in batches; returns candidates with score, reason and hook_line filled."""
    out: list[Candidate] = []
    notes_path = settings.prompts_dir / "learned_notes.md"
    learned = notes_path.read_text(encoding="utf-8") if notes_path.exists() else "(none yet)"
    for b in range(0, len(located), BATCH):
        batch = located[b:b + BATCH]
        items = [{"index": i, "title": t.title, "start": round(t.start_time, 2), "end": round(t.end_time, 2),
                  "duration": round(t.end_time - t.start_time, 1), "text": clip_text(segments, t.start_time, t.end_time)}
                 for i, t in enumerate(batch)]
        scored = llm.call_json("score", {"niche": settings.channel.niche, "learned_notes": learned, "candidates": items},
                               list[ScoredClip], job_id=job_id)
        by_index = {s.index: s for s in scored}
        for i, t in enumerate(batch):
            s = by_index.get(i)
            if s is None:
                continue
            out.append(Candidate(start=t.start_time, end=t.end_time, score=min(1.0, s.final_score + analytics_bonus),
                                 reason=s.reason, hook_line=s.hook_line, title=t.title, selected_by="llm"))
    return out
