"""Step 3: score located candidates 0-1 with a reason and a hook line."""
from __future__ import annotations

from typing import Any

from shorts.stages.clip_selector.refine import Candidate
from shorts.stages.clip_selector.schemas import LocatedTopic, ScoredClip

BATCH = 8


def clip_text(segments: list[dict[str, Any]], start: float, end: float) -> str:
    """Transcript text between two times."""
    return " ".join(s["text"] for s in segments if s["end"] > start and s["start"] < end).strip()


def performance_notes(conn, limit: int = 15) -> str:
    """What real viewers did with past Shorts: best and worst by retention, from the analytics table.

    Empty until the Analyst has stored numbers. Fed to the score prompt so picks follow what your audience clicks and watches.
    """
    if conn is None:
        return ""
    rows = conn.execute(
        """SELECT c.title, c.hook_line, c.end_s - c.start_s AS dur, a.views, a.avg_view_pct
           FROM analytics a JOIN uploads u ON u.video_id = a.video_id JOIN clips c ON c.id = u.clip_id
           WHERE a.id IN (SELECT MAX(id) FROM analytics GROUP BY video_id) AND a.views IS NOT NULL
           ORDER BY a.avg_view_pct DESC""").fetchall()
    if not rows:
        return ""
    def line(r):
        pct = f"{r['avg_view_pct']:.0f}% watched" if r["avg_view_pct"] is not None else "retention unknown"
        return f'- "{r["title"]}" ({r["dur"]:.0f}s, {r["views"]} views, {pct}); opened with: "{r["hook_line"]}"'
    half = max(1, min(limit, len(rows)) // 2)
    best, worst = rows[:half], rows[-half:] if len(rows) > half else []
    text = "Best performers on this channel (copy what they do):\n" + "\n".join(line(r) for r in best)
    if worst:
        text += "\nWeakest performers (avoid what they do):\n" + "\n".join(line(r) for r in worst)
    return text


def score_candidates(llm, located: list[LocatedTopic], segments: list[dict[str, Any]], settings, job_id: int,
                     analytics_bonus: float = 0.0, conn=None) -> list[Candidate]:
    """Score in batches; returns candidates with score, reason, hook_line and engagement signals filled."""
    out: list[Candidate] = []
    notes_path = settings.prompts_dir / "learned_notes.md"
    parts = [notes_path.read_text(encoding="utf-8")] if notes_path.exists() else []
    perf = performance_notes(conn)
    if perf:
        parts.append(perf)
    learned = "\n\n".join(parts) or "(no data yet: use general Shorts best practice)"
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
                                 reason=s.reason, hook_line=s.hook_line, title=t.title, selected_by="llm",
                                 signals=dict(s.signals)))
    return out
