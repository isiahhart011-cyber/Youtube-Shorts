"""Agent 6, Reviewer: automated checks, an LLM check, then the approval gate."""
from __future__ import annotations

import json

from shorts.core import db
from shorts.core.errors import ClaudeAnswerNeeded, StageError
from shorts.core.models import Job
from shorts.core.stage import Stage, StageContext, read_json
from shorts.stages.reviewer import checks as checks_mod
from shorts.stages.reviewer.gate import decide, notify_discord
from shorts.stages.reviewer.llm_check import llm_review
from shorts.core.text import clip_transcript


class ReviewerStage(Stage):
    name = "reviewer"

    def run(self, job: Job, ctx: StageContext) -> None:
        s = ctx.settings
        folder = ctx.job_dir(job)
        segments = read_json(folder / "transcript.json")["segments"]
        statuses = ["described"] + (["pending_review", "rejected_auto"] if ctx.force else [])
        clips = db.list_clips(ctx.conn, job.id, statuses=statuses)
        all_clips = db.list_clips(ctx.conn)
        for clip in clips:
            results = checks_mod.run_all(clip, folder, segments, all_clips, min_s=s.clip.min_seconds, max_s=s.clip.max_seconds,
                                         target_lufs=s.editor.target_lufs)
            verdict = None
            try:
                v = llm_review(ctx.get_llm(job), niche=s.channel.niche, title=clip.title or "", description=clip.description or "",
                               transcript=clip_transcript(segments, clip.start_s, clip.end_s), checks=results, job_id=job.id)
                verdict = v.verdict
                results["llm"] = {"ok": v.verdict != "fail", "detail": f"{v.verdict}: {'; '.join(v.issues) or 'no issues'}",
                                  "suggested_title": v.suggested_title}
            except ClaudeAnswerNeeded:
                raise
            except StageError as exc:
                self.log.warning("clip %s: LLM review unavailable (%s); a human must review it", clip.id, exc.message)
                results["llm"] = {"ok": True, "detail": f"skipped: {exc.message}"}
                verdict = "warn"
            status = decide({k: v for k, v in results.items() if k != "llm"}, verdict, s.review.auto_approve)
            db.update_clip(ctx.conn, clip.id, checks=json.dumps(results), status=status,
                           reviewed_at=db.now() if status == "approved" else None,
                           review_note="auto-approved" if status == "approved" else None)
            failed = [f"{k}: {v['detail']}" for k, v in results.items() if not v["ok"]]
            self.log.info("clip %s -> %s%s", clip.id, status, f" ({'; '.join(failed)})" if failed else "")
            if status == "pending_review" and s.review.notify == "discord" and s.discord_webhook_url:
                try:
                    notify_discord(s.discord_webhook_url, clip.title or "", clip.thumb_path, clip.id)
                except OSError as exc:
                    self.log.warning("Discord notification failed: %s", exc)
