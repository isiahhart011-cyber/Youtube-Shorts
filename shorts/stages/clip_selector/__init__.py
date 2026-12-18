"""Agent 3, Clip Selector: pick the best standalone 15-60 s moments.

Follows the multi-step approach of autoclip (MIT, github.com/zhouxiaoka/autoclip):
topics -> exact location -> 0-1 score with reason -> plain-code repair, with a no-LLM fallback.
"""
from __future__ import annotations

from dataclasses import asdict

from shorts.core import db
from shorts.core.errors import ClaudeAnswerNeeded, StageError
from shorts.core.models import Job
from shorts.core.stage import Stage, StageContext, read_json, write_json_atomic
from shorts.stages.clip_selector.fallback import loudness_per_second, pick_windows
from shorts.stages.clip_selector.locate import locate_topics
from shorts.stages.clip_selector.refine import Candidate, refine
from shorts.stages.clip_selector.score import clip_text, score_candidates
from shorts.stages.clip_selector.topics import chunk_srt, find_topics


def first_sentence(text: str) -> str:
    for mark in (". ", "? ", "! "):
        if mark in text:
            return text.split(mark)[0] + mark.strip()
    return " ".join(text.split()[:14])


class ClipSelectorStage(Stage):
    name = "clip_selector"

    def run(self, job: Job, ctx: StageContext) -> None:
        s = ctx.settings
        folder = ctx.job_dir(job)
        if not (folder / "transcript.json").exists():
            raise self.fail(job, "No transcript found.", "Run the ingest stage first.")
        transcript = read_json(folder / "transcript.json")
        segments = transcript["segments"]
        chunks = read_json(folder / "chunks.json")

        picks: list[Candidate] = []
        if s.clip_selector.mode == "llm":
            try:
                picks = self._llm_pick(job, ctx, segments, chunks)
            except ClaudeAnswerNeeded:
                raise
            except StageError as exc:
                self.log.warning("job %s: LLM clip selection failed (%s); using the local fallback", job.id, exc.message)
                picks = []
            if not picks:
                self.log.info("job %s: no LLM picks passed the bar; trying the local fallback", job.id)
        if not picks:
            picks = self._fallback(job, ctx, folder, segments, transcript.get("duration") or segments[-1]["end"])
        if not picks:
            raise self.fail(job, "No clip between the min and max length could be found.",
                            "Check clip.min_seconds / clip.max_seconds, or lower clip_selector.min_score.")

        db.delete_clips(ctx.conn, job.id)
        rows = []
        for c in picks:
            hook = c.hook_line or first_sentence(clip_text(segments, c.start, c.end))
            clip_id = db.add_clip(ctx.conn, job.id, c.start, c.end, c.score, c.reason, hook, c.selected_by)
            rows.append({"clip_id": clip_id, **asdict(c), "hook_line": hook})
        write_json_atomic(folder / "clips.json", rows)
        for r in rows:
            self.log.info("clip %s  %.1f-%.1fs  score %.2f  %s", r["clip_id"], r["start"], r["end"], r["score"], r["reason"])

    def _llm_pick(self, job: Job, ctx: StageContext, segments, chunks) -> list[Candidate]:
        s = ctx.settings
        llm = ctx.get_llm(job)
        folder = ctx.job_dir(job)
        located_all = []
        for chunk in chunks:
            srt = chunk_srt(segments, chunk["segment_ids"])
            topics = find_topics(llm, chunk, srt, s, job.id)
            located = locate_topics(llm, topics, srt, chunk, s, job.id)
            located_all.extend(located)
        write_json_atomic(folder / "candidates_located.json", [l.model_dump() for l in located_all])
        scored = score_candidates(llm, located_all, segments, s, job.id, conn=ctx.conn)
        write_json_atomic(folder / "candidates_scored.json", [asdict(c) for c in scored])
        cs = s.clip_selector
        return refine(scored, segments, min_s=s.clip.min_seconds, max_s=s.clip.max_seconds, snap_window=cs.snap_window_s,
                      min_score=cs.min_score, max_clips=cs.max_clips_per_source)

    def _fallback(self, job: Job, ctx: StageContext, folder, segments, duration: float) -> list[Candidate]:
        s = ctx.settings
        loud = loudness_per_second(folder / "audio.wav")
        windows = pick_windows(segments, loud, duration, min_s=s.clip.min_seconds, max_s=s.clip.max_seconds,
                               count=s.clip_selector.max_clips_per_source)
        return refine(windows, segments, min_s=s.clip.min_seconds, max_s=s.clip.max_seconds,
                      snap_window=s.clip_selector.snap_window_s, min_score=0.0, max_clips=s.clip_selector.max_clips_per_source)
