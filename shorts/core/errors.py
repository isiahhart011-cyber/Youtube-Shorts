"""Error types shared by every stage."""
from __future__ import annotations


class ShortsError(Exception):
    """Base class for pipeline errors that carry a user-facing hint."""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        return self.message if not self.hint else f"{self.message}\nHint: {self.hint}"


class ConfigError(ShortsError):
    """A missing or invalid setting in config.yaml or .env."""


class StageError(ShortsError):
    """A stage failed for one job. Raised with the stage name, job id, message and a hint."""

    def __init__(self, stage: str, job_id: int | None, message: str, hint: str = "") -> None:
        super().__init__(message, hint)
        self.stage = stage
        self.job_id = job_id

    def __str__(self) -> str:
        head = f"[{self.stage}] job {self.job_id}: {self.message}" if self.job_id is not None else f"[{self.stage}] {self.message}"
        return head if not self.hint else f"{head}\nHint: {self.hint}"


class ClaudeAnswerNeeded(StageError):
    """llm.provider is claude_code and a question is waiting in claude_inbox/ for Claude Code to answer.

    Stages must let this propagate (never swallow it into a fallback): the stage is rerun once the answer exists.
    """
