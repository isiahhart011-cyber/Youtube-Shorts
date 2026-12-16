"""Two-pass loudness normalisation and an optional ducked music bed.

`parse_loudnorm` and the two-pass loudnorm filter are copied and adapted from autoclip
(https://github.com/zhouxiaoka/autoclip, commit 85f8904, backend/services/studio/audio.py),
Copyright (c) 2024 AutoClip Team, MIT License (see AUTOCLIP_LICENSE).
Changes: target loudness and true peak come from config instead of constants.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from shorts.core import ffmpeg

_RESAMPLE = "aresample=48000:async=1:first_pts=0"
MUSIC_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


def loudnorm_args(target_lufs: float, true_peak: float, lra: float = 11.0) -> str:
    return f"loudnorm=I={target_lufs}:TP={true_peak}:LRA={lra}"


def parse_loudnorm(text: str) -> dict | None:
    """The measured block loudnorm prints with print_format=json, or None."""
    end = text.rfind("}")
    start = text.rfind("{", 0, end)
    if start < 0 or end < 0:
        return None
    try:
        data = json.loads(text[start:end + 1])
        values = {key: float(data[key]) for key in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
    except (KeyError, TypeError, ValueError):
        return None
    # Silence measures -inf / -70; a second pass would only add noise gain.
    if values["input_i"] <= -60 or any(value != value or abs(value) == float("inf") for value in values.values()):
        return None
    return values


def measure(path: Path, target_lufs: float, true_peak: float, stage: str = "editor", job_id: int | None = None) -> dict | None:
    """First loudnorm pass over a file's audio."""
    proc = ffmpeg.run(["-nostats", "-i", path, "-map", "0:a:0", "-vn", "-sn", "-dn",
                       "-af", f"{_RESAMPLE},{loudnorm_args(target_lufs, true_peak)}:print_format=json", "-f", "null", "-"],
                      stage, job_id)
    return parse_loudnorm(ffmpeg.stderr_text(proc))


def loudnorm_filter(measured: dict | None, target_lufs: float, true_peak: float) -> str:
    """Second-pass loudnorm when measured, else single-pass loudnorm."""
    if not measured:
        return f"{_RESAMPLE},{loudnorm_args(target_lufs, true_peak)},aresample=48000"
    second = (f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
              f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
              f":offset={measured['target_offset']}:linear=true")
    # loudnorm works at 192 kHz; bring it back to the 48 kHz the encode uses.
    return f"{_RESAMPLE},{loudnorm_args(target_lufs, true_peak)}{second},aresample=48000"


def pick_music(folder: Path, seed: int) -> Path | None:
    """A music file from assets/music, chosen deterministically per clip."""
    tracks = sorted(p for p in folder.glob("*") if p.suffix.lower() in MUSIC_EXTS)
    return random.Random(seed).choice(tracks) if tracks else None


def music_mix_filter(speech_label: str, music_label: str, volume: float, out_label: str = "aout") -> str:
    """Duck the music under speech with sidechaincompress, then mix."""
    return (f"[{speech_label}]asplit=2[sp][key];"
            f"[{music_label}]volume={volume},aresample=48000[mus];"
            f"[mus][key]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=300[ducked];"
            f"[sp][ducked]amix=inputs=2:duration=first:normalize=0[{out_label}]")
