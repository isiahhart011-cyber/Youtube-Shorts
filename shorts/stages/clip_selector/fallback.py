"""Fallback picker with no LLM: windows with dense speech and strong loudness."""
from __future__ import annotations

import wave
from pathlib import Path
from typing import Any

import numpy as np

from shorts.stages.clip_selector.refine import Candidate, overlap_fraction


def loudness_per_second(audio: Path) -> np.ndarray:
    """RMS level per second of a mono 16-bit WAV, in dB (silence near -90)."""
    with wave.open(str(audio), "rb") as w:
        rate = w.getframerate()
        frames = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            frames = frames.reshape(-1, w.getnchannels()).mean(axis=1)
    seconds = len(frames) // rate
    if seconds == 0:
        return np.array([-90.0])
    blocks = frames[: seconds * rate].reshape(seconds, rate)
    rms = np.sqrt((blocks ** 2).mean(axis=1))
    return 20 * np.log10(np.maximum(rms, 1e-4))


def words_per_second(segments: list[dict[str, Any]], duration: float) -> np.ndarray:
    """How many words start in each second of the source."""
    counts = np.zeros(int(duration) + 1)
    for seg in segments:
        words = seg.get("words") or []
        if words:
            for w in words:
                i = int(w["start"])
                if 0 <= i < len(counts):
                    counts[i] += 1
        else:
            i = int(seg["start"])
            if 0 <= i < len(counts):
                counts[i] += len(seg["text"].split())
    return counts


def pick_windows(segments: list[dict[str, Any]], loudness: np.ndarray, duration: float, *,
                 min_s: float, max_s: float, count: int) -> list[Candidate]:
    """Best non-overlapping windows by speech density (60%) and loudness (40%), scored 0-1."""
    length = int(max(min_s, min(max_s, 35)))
    if duration < length:
        length = int(duration)
    wps = words_per_second(segments, duration)
    loud = np.resize(loudness, len(wps))
    windows: list[Candidate] = []
    for start in range(0, max(1, int(duration) - length + 1), 5):
        density = wps[start:start + length].mean()
        level = loud[start:start + length].mean()
        windows.append(Candidate(start=float(start), end=float(start + length), score=0.0,
                                 reason="", selected_by="fallback", notes=[f"{density:.2f}", f"{level:.1f}"]))
    if not windows:
        return []
    dens = np.array([float(w.notes[0]) for w in windows])
    lev = np.array([float(w.notes[1]) for w in windows])

    def norm(a: np.ndarray) -> np.ndarray:
        span = a.max() - a.min()
        return (a - a.min()) / span if span > 0 else np.ones_like(a)
    scores = 0.6 * norm(dens) + 0.4 * norm(lev)
    for w, s, d in zip(windows, scores, dens):
        w.score = round(float(s), 3)
        w.reason = f"Picked without the LLM: {d:.1f} words per second of steady speech and strong audio level."
        w.notes = []
    picked: list[Candidate] = []
    for w in sorted(windows, key=lambda x: x.score, reverse=True):
        if any(overlap_fraction(w, p) > 0 for p in picked):
            continue
        picked.append(w)
        if len(picked) >= count * 3:
            break
    return picked
