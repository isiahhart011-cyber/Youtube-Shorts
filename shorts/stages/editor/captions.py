"""Animated burned-in captions (.ass via pysubs2): 2-4 words per line, current word highlighted."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pysubs2

from shorts.core.config import CaptionConfig

PLAY_W, PLAY_H = 1080, 1920


def ass_color(value: str) -> pysubs2.Color:
    """'&HAABBGGRR' (ASS order) to a pysubs2 Color."""
    hexpart = value.upper().replace("&H", "").replace("&", "").rjust(8, "0")
    a, b, g, r = (int(hexpart[i:i + 2], 16) for i in range(0, 8, 2))
    return pysubs2.Color(r, g, b, a)


def ass_inline(value: str) -> str:
    """'&HAABBGGRR' to the inline override form '&HBBGGRR&'."""
    hexpart = value.upper().replace("&H", "").replace("&", "").rjust(8, "0")
    return f"&H{hexpart[2:]}&"


def clean_word(word: str) -> str:
    return re.sub(r"[{}\\]", "", word).strip()


def group_words(words: list[dict[str, Any]], per_line: int, max_gap: float = 0.8) -> list[list[dict[str, Any]]]:
    """Group words into caption lines; a long pause or sentence end starts a new line."""
    lines: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for w in words:
        if cur and (len(cur) >= per_line or w["start"] - cur[-1]["end"] > max_gap):
            lines.append(cur)
            cur = []
        cur.append(w)
        if cur and cur[-1]["word"].endswith((".", "?", "!")):
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    return lines


def build_ass(words: list[dict[str, Any]], style: CaptionConfig, out: Path, *, hook_text: str = "",
              hook_seconds: float = 0.0, font_override: str | None = None) -> pysubs2.SSAFile:
    """Write the caption file; returns it for inspection in tests."""
    subs = pysubs2.SSAFile()
    subs.info["PlayResX"] = str(PLAY_W)
    subs.info["PlayResY"] = str(PLAY_H)
    subs.info["WrapStyle"] = "0"
    font = font_override or style.font
    margin_v = int(PLAY_H * (1 - style.position_pct / 100))
    subs.styles["Caption"] = pysubs2.SSAStyle(
        fontname=font, fontsize=style.size, primarycolor=ass_color(style.color), outlinecolor=pysubs2.Color(0, 0, 0, 0),
        backcolor=pysubs2.Color(0, 0, 0, 128), bold=True, outline=style.outline, shadow=2,
        alignment=pysubs2.Alignment.BOTTOM_CENTER, marginl=80, marginr=80, marginv=margin_v)
    subs.styles["Hook"] = pysubs2.SSAStyle(
        fontname=font, fontsize=int(style.size * 0.85), primarycolor=pysubs2.Color(255, 255, 255, 0),
        outlinecolor=pysubs2.Color(0, 0, 0, 0), backcolor=pysubs2.Color(0, 0, 0, 100), bold=True, outline=style.outline,
        borderstyle=3, alignment=pysubs2.Alignment.TOP_CENTER, marginl=90, marginr=90, marginv=260)
    highlight = ass_inline(style.highlight_color)
    lines = group_words(words, style.words_per_line)
    for li, line in enumerate(lines):
        line_end = lines[li + 1][0]["start"] if li + 1 < len(lines) else line[-1]["end"] + 0.3
        line_end = min(line_end, line[-1]["end"] + 0.6)
        for wi, w in enumerate(line):
            start = w["start"]
            end = line[wi + 1]["start"] if wi + 1 < len(line) else line_end
            if end <= start:
                continue
            parts = []
            for k, other in enumerate(line):
                text = clean_word(other["word"]).upper()
                parts.append(f"{{\\c{highlight}}}{text}{{\\r}}" if k == wi else text)
            subs.append(pysubs2.SSAEvent(start=int(start * 1000), end=int(end * 1000), style="Caption", text=" ".join(parts)))
    if hook_text and hook_seconds > 0:
        text = clean_word(hook_text)
        if len(text) > 70:
            text = text[:67].rsplit(" ", 1)[0] + "..."
        subs.append(pysubs2.SSAEvent(start=0, end=int(hook_seconds * 1000), style="Hook", text=text))
    subs.save(str(out))
    return subs


def caption_coverage(ass_path: Path, words: list[dict[str, Any]]) -> float:
    """Share of spoken words whose midpoint falls inside a caption event (used by the Reviewer)."""
    if not words:
        return 1.0
    subs = pysubs2.load(str(ass_path))
    spans = [(e.start / 1000, e.end / 1000) for e in subs if e.style == "Caption"]
    covered = sum(1 for w in words if any(a <= (w["start"] + w["end"]) / 2 <= b for a, b in spans))
    return covered / len(words)
