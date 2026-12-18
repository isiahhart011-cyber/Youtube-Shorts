"""Learning: compare the best and worst Shorts and write what works where the Clip Selector reads it.

Outputs, both in config/prompts/<style>/:
- learned_notes.md: plain-language patterns, pasted into the score prompt (older versions in learned_notes_history/)
- keyword_bonus.json: {"keyword": bonus} topic nudges, each capped at +/- analyst.max_keyword_bonus
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from shorts.core.logging import get_logger

log = get_logger("analyst")
NOTES = "learned_notes.md"
HISTORY = "learned_notes_history"
BONUS = "keyword_bonus.json"
GROUP = 5  # Shorts compared at each end


class Lessons(BaseModel):
    notes: list[str] = Field(default_factory=list, max_length=12)
    keyword_bonus: dict[str, float] = Field(default_factory=dict)


def clip_transcript(settings, job_id: int, start: float, end: float, max_chars: int = 900) -> str:
    path = settings.job_dir(job_id) / "transcript.json"
    try:
        segments = json.loads(path.read_text(encoding="utf-8"))["segments"]
    except (OSError, ValueError, KeyError):
        return ""
    text = " ".join(s["text"].strip() for s in segments if s["end"] > start and s["start"] < end)
    return text[:max_chars]


def examples(settings, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"title": r["title"], "duration_s": round(r["duration_s"] or 0), "views": r["views"],
             "avg_view_pct": r["avg_view_pct"], "performance": r["performance"],
             "selector_score": r["clip_score"], "selector_reason": r["reason"], "hook_line": r["hook_line"],
             "transcript": clip_transcript(settings, r["job_id"], r["start_s"], r["end_s"])} for r in rows]


def clamp_bonus(raw: dict[str, float], cap: float) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in raw.items():
        key = str(k).strip().lower()
        if not key:
            continue
        try:
            out[key] = round(max(-cap, min(cap, float(v))), 3)
        except (TypeError, ValueError):
            continue
    return out


def write_notes(prompts_dir: Path, lessons: Lessons, measured: int, keep: int, cap: float,
                now: datetime | None = None) -> Path:
    """Save the new notes, moving the old file into the history folder and keeping only the newest `keep` there."""
    now = now or datetime.now(timezone.utc)
    notes = prompts_dir / NOTES
    history = prompts_dir / HISTORY
    if notes.exists():
        history.mkdir(parents=True, exist_ok=True)
        notes.replace(history / f"learned_notes-{now.strftime('%Y%m%dT%H%M%S')}.md")
        for old in sorted(history.glob("learned_notes-*.md"))[:-keep]:
            old.unlink()
    body = "\n".join(f"- {n.strip()}" for n in lessons.notes if n.strip())
    notes.write_text(f"Lessons from {measured} of this channel's Shorts (updated {now.date().isoformat()}):\n{body}\n",
                     encoding="utf-8")
    (prompts_dir / BONUS).write_text(json.dumps(clamp_bonus(lessons.keyword_bonus, cap), indent=1, sort_keys=True),
                                     encoding="utf-8")
    return notes


def learn(settings, llm, rows: list[dict[str, Any]], now: datetime | None = None) -> Path:
    """Ask the LLM what the best Shorts share that the worst lack, and save the answer."""
    ranked = sorted(rows, key=lambda r: r["performance"], reverse=True)
    n = min(GROUP, len(ranked) // 2) or 1
    best, worst = ranked[:n], ranked[-n:] if len(ranked) > n else []
    lessons = llm.call_json("learn", {"niche": settings.channel.niche, "best": examples(settings, best),
                                      "worst": examples(settings, worst), "max_bonus": settings.analyst.max_keyword_bonus},
                            Lessons)
    path = write_notes(settings.prompts_dir, lessons, len(rows), settings.analyst.keep_versions,
                       settings.analyst.max_keyword_bonus, now)
    log.info("learned %d lessons from %d Shorts; saved %s", len(lessons.notes), len(rows), path)
    return path


def load_bonus(prompts_dir: Path) -> dict[str, float]:
    try:
        data = json.loads((prompts_dir / BONUS).read_text(encoding="utf-8"))
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def keyword_bonus(text: str, bonus: dict[str, float], cap: float) -> float:
    """Sum of the bonuses whose keyword appears in the text (whole words), capped at +/- cap."""
    low = text.lower()
    total = sum(v for k, v in bonus.items() if re.search(rf"\b{re.escape(k)}\b", low))
    return round(max(-cap, min(cap, total)), 3)
