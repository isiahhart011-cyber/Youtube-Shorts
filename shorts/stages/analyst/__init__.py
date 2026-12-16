"""Agent 8, Analyst (later phase): pull views and retention and feed them back into clip scoring.

Not built yet. See docs/BUILD_PROMPTS.md, Part C, Agent 8.
"""
from __future__ import annotations

from shorts.core.models import Job
from shorts.core.stage import Stage, StageContext


class AnalystStage(Stage):
    name = "analyst"

    def run(self, job: Job, ctx: StageContext) -> None:
        raise NotImplementedError("The Analyst is a later phase; build it after the first real uploads (BUILD_PROMPTS.md Agent 8).")
