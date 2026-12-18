"""Pydantic shapes for the Clip Selector's LLM replies."""
from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator


def parse_time(value: float | int | str) -> float:
    """Seconds from a number or an 'HH:MM:SS,mmm' / 'MM:SS.mmm' string."""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", ".")
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    parts = text.split(":")
    if not 2 <= len(parts) <= 3:
        raise ValueError(f"cannot read time {value!r}")
    secs = 0.0
    for p in parts:
        secs = secs * 60 + float(p)
    return secs


class Topic(BaseModel):
    title: str
    key_points: list[str] = []
    approx_start: float
    approx_end: float

    _t = field_validator("approx_start", "approx_end", mode="before")(lambda cls, v: parse_time(v))


class LocatedTopic(BaseModel):
    title: str
    start_time: float
    end_time: float

    _t = field_validator("start_time", "end_time", mode="before")(lambda cls, v: parse_time(v))


class ScoredClip(BaseModel):
    index: int
    final_score: float = Field(ge=0, le=1)
    reason: str
    hook_line: str = ""
    #: 0-10 per engagement signal (hook, curiosity, emotion, payoff, shareability); optional for older replies
    signals: dict[str, float] = {}

    @field_validator("signals", mode="before")
    @classmethod
    def _signals(cls, v):
        if not isinstance(v, dict):
            return {}
        out = {}
        for k, val in v.items():
            try:
                out[str(k)] = max(0.0, min(10.0, float(val)))
            except (TypeError, ValueError):
                continue
        return out
