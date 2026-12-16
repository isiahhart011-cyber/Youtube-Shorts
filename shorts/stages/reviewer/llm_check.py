"""LLM review: context, overpromising titles and sensitive content."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class Verdict(BaseModel):
    verdict: Literal["pass", "warn", "fail"]
    issues: list[str] = []
    suggested_title: str | None = None


def llm_review(llm, *, niche: str, title: str, description: str, transcript: str, checks: dict, job_id: int) -> Verdict:
    return llm.call_json("review", {"niche": niche, "title": title, "description": description,
                                    "transcript": transcript, "checks": checks}, Verdict, job_id=job_id)
