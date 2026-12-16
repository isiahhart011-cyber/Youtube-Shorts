"""FFmpeg and ffprobe helpers. Never uses shell=True; every command is logged at DEBUG."""
from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from shorts.core.errors import StageError
from shorts.core.logging import get_logger

log = get_logger("ffmpeg")
INSTALL_HINT = "FFmpeg not found on PATH. Install it: see README step 2."


@dataclass
class ProbeResult:
    """What ffprobe tells us about a media file."""

    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    video_codec: str | None = None
    audio_codec: str | None = None


def check_installed() -> tuple[bool, str]:
    """(ok, message) for ffmpeg and ffprobe on PATH."""
    missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
    if missing:
        return False, f"missing: {', '.join(missing)}"
    out = subprocess.run(["ffmpeg", "-hide_banner", "-version"], capture_output=True, text=True, check=False)
    first = (out.stdout or "").splitlines()[:1]
    return True, first[0] if first else "ffmpeg found"


def _require(stage: str, job_id: int | None) -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise StageError(stage, job_id, "FFmpeg or ffprobe is not installed.", INSTALL_HINT)


def run(args: Sequence[str], stage: str = "ffmpeg", job_id: int | None = None, timeout: float | None = None,
        capture_stdout: bool = False, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Run ffmpeg with `args` (without the leading 'ffmpeg'). Raises StageError with the stderr tail on failure."""
    _require(stage, job_id)
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", *[str(a) for a in args]]
    log.debug("ffmpeg command: %s%s", shlex.join(cmd), f"  (in {cwd})" if cwd else "")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=not capture_stdout, check=False, timeout=timeout, cwd=cwd)
    except subprocess.TimeoutExpired as exc:
        raise StageError(stage, job_id, f"FFmpeg timed out after {timeout}s.", "Try a shorter clip or a faster preset.") from exc
    if proc.returncode != 0:
        stderr = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode("utf-8", "replace")
        tail = "\n".join(stderr.strip().splitlines()[-20:])
        raise StageError(stage, job_id, f"FFmpeg failed (exit {proc.returncode}):\n{tail}",
                         "Rerun with -v to see the full command in the log, then try it by hand.")
    return proc


def stderr_text(proc: subprocess.CompletedProcess) -> str:
    """The stderr of a finished run as text."""
    err = proc.stderr
    return err if isinstance(err, str) else (err or b"").decode("utf-8", "replace")


def probe(path: Path, stage: str = "probe", job_id: int | None = None) -> ProbeResult:
    """Duration, size, frame rate and audio presence of a media file."""
    _require(stage, job_id)
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    log.debug("ffprobe command: %s", shlex.join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise StageError(stage, job_id, f"ffprobe could not read {path}: {proc.stderr.strip()[-500:]}",
                         "Check the file is a complete video in a common format (mp4, mov, mkv, webm).")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float(data.get("format", {}).get("duration") or (video or {}).get("duration") or 0)
    fps = 0.0
    if video:
        rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
        num, _, den = rate.partition("/")
        try:
            fps = float(num) / float(den or 1) if float(den or 1) else 0.0
        except ValueError:
            fps = 0.0
    return ProbeResult(
        duration=duration,
        width=int((video or {}).get("width") or 0),
        height=int((video or {}).get("height") or 0),
        fps=round(fps, 3),
        has_audio=audio is not None,
        video_codec=(video or {}).get("codec_name"),
        audio_codec=(audio or {}).get("codec_name"),
    )
