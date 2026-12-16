"""Shot-aware 9:16 reframing with YuNet face tracking.

Much of this file is copied and adapted from autoclip
(https://github.com/zhouxiaoka/autoclip, commit 85f8904, backend/services/studio/framing_parts/
geometry.py and detection.py), Copyright (c) 2024 AutoClip Team, MIT License (see AUTOCLIP_LICENSE).
Changes: removed the app's Scene/CropPoint models and render-limit helpers, simplified the
face observation to one frame per sample, and added exponential-moving-average smoothing.
"""
from __future__ import annotations

import statistics
import subprocess
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from shorts.core.logging import get_logger

log = get_logger("editor.reframe")

# --- constants from autoclip ---------------------------------------------------
MIN_HOLD = 2
MIN_JUMP = 0.12
_EDGE_TOUCH = 0.02  # a box this close to the frame border is cut off by the source, not a full head
CUT_EDGE = 0.006
MIN_SHOT = 0.4
MAX_SHOTS = 120
CUT_MARGIN = 0.3
LONG_SHOT = 6.0
PAIR_GAP = 0.25
SAMPLE_INTERVAL = 1.0
TAIL_SHOT = 0.15
TRACK_SCORE = 0.6
# --- our additions ----------------------------------------------------------------
EMA_ALPHA = 0.5          # weight of the newest sample when smoothing face positions
STILL_SPREAD = 0.04      # a face whose crop moves less than this across a shot gets a fixed crop
EASE_SECONDS = 0.6       # camera moves inside a shot glide over this long
YUNET_FILE = "face_detection_yunet_2023mar.onnx"
YUNET_URLS = [
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
]


@dataclass
class CropPoint:
    """From `start` (seconds into the clip) the window sits at `crop_x` (0 = left edge, 1 = right edge)."""

    start: float
    crop_x: float
    ease: float = 0.0


# --- geometry (autoclip geometry.py) --------------------------------------------

def window_fraction(source_w: int, source_h: int, out_w: int, out_h: int) -> float:
    """Width of the crop window as a fraction of the source width, for a cover-scaled crop."""
    scale = max(out_w / source_w, out_h / source_h)
    return min(1.0, out_w / (source_w * scale))


def crop_x_for_center(center_x: float, fraction: float) -> float:
    """crop filter uses x=(iw-ow)*crop_x; place the window so `center_x` (0..1) sits in its middle."""
    if fraction >= 1:
        return .5
    return max(0.0, min(1.0, (center_x - fraction / 2) / (1 - fraction)))


def crop_x_for_subject(center_x: float, width: float, fraction: float) -> float:
    """Place the window on a face box, shifting inward when the head is sliced by the frame border."""
    if fraction >= 1 or width <= 1e-6:
        return crop_x_for_center(center_x, fraction)
    left = center_x - width / 2
    right = center_x + width / 2
    touches_left = left <= _EDGE_TOUCH
    touches_right = right >= 1 - _EDGE_TOUCH
    if touches_left == touches_right:
        return crop_x_for_center(center_x, fraction)
    pad = min(width, fraction / 2)
    if touches_left:
        need_left, need_right = center_x, min(1.0, right + pad)
    else:
        need_left, need_right = max(0.0, left - pad), center_x
    if need_right - need_left > fraction + 1e-6:
        return crop_x_for_center(center_x, fraction)
    return crop_x_for_center((need_left + need_right) / 2, fraction)


def segment_track(samples: list[tuple[float, float]], min_hold: int = MIN_HOLD, min_jump: float = MIN_JUMP) -> list[dict[str, float]]:
    """Turn (time, crop_x) samples into hold segments.

    The window only moves when a clearly different position persists for `min_hold` samples,
    so a single glance to the other person does not swing the frame back and forth.
    """
    if not samples:
        return []
    track: list[dict[str, float]] = []
    current = samples[0][1]
    track.append({"start": 0.0, "crop_x": round(current, 3)})
    pending: list[tuple[float, float]] = []
    for t, x in samples[1:]:
        if abs(x - current) < min_jump:
            pending = []
            continue
        if pending and abs(x - pending[0][1]) >= min_jump:
            pending = []
        pending.append((t, x))
        if len(pending) >= min_hold:
            current = statistics.median(v for _, v in pending)
            track.append({"start": round(pending[0][0], 2), "crop_x": round(current, 3)})
            pending = []
    return track


def crop_expression(points: Sequence[CropPoint], fallback: float = 0.5) -> str:
    """FFmpeg expression for the crop window position over time (t is clip-relative).

    A point with ease > 0 lerps from the previous crop_x; ease 0 is a hard switch (used on shot cuts).
    """
    if not points:
        return f"{fallback}"
    if len(points) == 1:
        return f"{points[0].crop_x}"
    expression = f"{points[0].crop_x}"
    prev_x = points[0].crop_x
    for point in points[1:]:
        start = max(0.0, round(point.start - (CUT_EDGE if point.ease == 0 else 0), 3))
        if point.ease > 0 and point.crop_x != prev_x:
            delta = round(point.crop_x - prev_x, 3)
            expression = (f"if(lt(t,{start}),{expression},"
                          f"if(lt(t,{start + point.ease}),({prev_x}+({delta})*(t-{start})/{point.ease}),{point.crop_x}))")
        else:
            expression = f"if(lt(t,{start}),{expression},{point.crop_x})"
        prev_x = point.crop_x
    return expression


# --- shots (autoclip detection.py) -------------------------------------------------

def detect_cuts(video: Path, threshold: float = 0.3) -> list[float]:
    """Hard cuts in the video as seconds, from FFmpeg's scene-change score."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "info", "-nostats", "-i", str(video), "-an",
           "-vf", f"scale=320:-2,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"]
    log.debug("ffmpeg command: %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    cuts = []
    for line in (proc.stderr or "").splitlines():
        if "pts_time:" not in line:
            continue
        try:
            cuts.append(float(line.split("pts_time:")[1].split()[0]))
        except (IndexError, ValueError):
            continue
    return sorted(set(round(c, 2) for c in cuts))


def split_shots(length: float, cuts: list[float], min_shot: float = MIN_SHOT, max_shots: int = MAX_SHOTS) -> list[tuple[float, float]]:
    """Turn cut times into (start, end) shots; cuts too close together collapse into one shot."""
    bounds = [0.0]
    for cut in sorted(cuts):
        if cut - bounds[-1] < min_shot or length - cut < TAIL_SHOT:
            continue
        bounds.append(cut)
    if len(bounds) > max_shots:
        step = len(bounds) / max_shots
        bounds = [bounds[int(i * step)] for i in range(max_shots)]
    return [(bounds[i], bounds[i + 1] if i + 1 < len(bounds) else length) for i in range(len(bounds))]


def sample_offsets(start: float, end: float) -> list[float]:
    """Where to look inside one shot: every SAMPLE_INTERVAL, clear of the cut frames."""
    length = end - start
    if length <= 0:
        return [start]
    if length < 0.8:
        return [start + length / 2]
    margin = min(CUT_MARGIN, (length - PAIR_GAP) / 2)
    first, last = start + margin, end - margin - PAIR_GAP
    if last <= first:
        return [(start + end) / 2]
    count = int((last - first) // SAMPLE_INTERVAL) + 1
    if count <= 1:
        return [(first + last) / 2]
    return [first + SAMPLE_INTERVAL * i for i in range(count)]


# --- smoothing (ours) ------------------------------------------------------------

def ema(values: Sequence[float], alpha: float = EMA_ALPHA) -> list[float]:
    """Exponential moving average, so the virtual camera eases instead of jumping."""
    out: list[float] = []
    for v in values:
        out.append(v if not out else alpha * v + (1 - alpha) * out[-1])
    return out


def frame_shot(samples: list[tuple[float, float | None]], shot_start: float, shot_length: float) -> list[CropPoint]:
    """Crop points for one shot from (time-in-clip, crop_x | None) samples.

    No usable face in most samples -> centre crop. A face that barely moves, or a short shot,
    gets one fixed crop at the median position. Longer shots follow the smoothed face with
    autoclip's hold-segment logic and glide between positions.
    """
    seen = [(t, x) for t, x in samples if x is not None]
    if not samples or len(seen) * 2 < len(samples):
        return [CropPoint(round(shot_start, 2), 0.5)]
    xs = [x for _, x in seen]
    if shot_length <= LONG_SHOT or len(seen) < 3 or max(xs) - min(xs) < STILL_SPREAD:
        return [CropPoint(round(shot_start, 2), round(statistics.median(xs), 3))]
    smoothed = list(zip([t - shot_start for t, _ in seen], ema(xs)))
    track = segment_track(smoothed)
    return [CropPoint(round(shot_start + p["start"], 2), p["crop_x"], 0.0 if i == 0 else EASE_SECONDS)
            for i, p in enumerate(track)]


def plan_from_shots(shots: list[tuple[float, float]], samples_by_shot: list[list[tuple[float, float | None]]]) -> list[CropPoint]:
    """Join per-shot crop points into one plan, dropping points that change nothing."""
    plan: list[CropPoint] = []
    for (start, end), samples in zip(shots, samples_by_shot):
        for p in frame_shot(samples, start, end - start):
            if plan and abs(plan[-1].crop_x - p.crop_x) < 1e-3:
                continue
            plan.append(p)
    if plan:
        plan[0] = CropPoint(0.0, plan[0].crop_x, 0.0)
    return plan


# --- face detection ---------------------------------------------------------------

def yunet_path(root: Path) -> Path:
    """The YuNet model file, downloaded once into assets/models/."""
    path = root / "assets" / "models" / YUNET_FILE
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        log.info("downloading the YuNet face model (230 KB) to %s", path)
        tmp = path.with_suffix(".tmp")
        errors = []
        for url in YUNET_URLS:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "shorts-pipeline"})
                with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - fixed https URLs
                    data = resp.read()
                if len(data) < 100_000:  # a Git LFS pointer, not the model
                    raise OSError(f"{url} returned {len(data)} bytes")
                tmp.write_bytes(data)
                tmp.replace(path)
                return path
            except OSError as exc:
                errors.append(f"{url}: {exc}")
        raise OSError("could not download the YuNet face model; download it by hand into assets/models/ "
                      "(see README Troubleshooting). " + " | ".join(errors))
    return path


def grab_frames(video: Path, times: list[float], width: int = 640) -> list[Any]:
    """Decode frames (BGR numpy arrays) at the given times."""
    import cv2
    import numpy as np
    frames = []
    for t in times:
        cmd = ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
               "-vf", f"scale={width}:-2", "-f", "image2pipe", "-vcodec", "png", "-"]
        proc = subprocess.run(cmd, capture_output=True, check=False)
        img = cv2.imdecode(np.frombuffer(proc.stdout, np.uint8), cv2.IMREAD_COLOR) if proc.stdout else None
        frames.append(img)
    return frames


def face_crop_x(detector, frame, fraction: float) -> float | None:
    """crop_x for the largest confident face in a frame, or None."""
    if frame is None:
        return None
    h, w = frame.shape[:2]
    detector.setInputSize((w, h))
    _, faces = detector.detect(frame)
    if faces is None or len(faces) == 0:
        return None
    # Two or more faces: largest for now. TODO: active speaker by mouth motion, as autoclip does.
    best = max(faces, key=lambda f: float(f[2]) * float(f[3]))
    if float(best[-1]) < TRACK_SCORE:
        return None
    cx = (float(best[0]) + float(best[2]) / 2) / w
    return crop_x_for_subject(cx, float(best[2]) / w, fraction)


def build_plan(video: Path, duration: float, src_w: int, src_h: int, root: Path, scene_threshold: float,
               out_w: int = 1080, out_h: int = 1920) -> list[CropPoint]:
    """The full crop plan for a clip: shots -> face samples -> smoothed crop points."""
    import cv2
    fraction = window_fraction(src_w, src_h, out_w, out_h)
    if fraction >= 1:
        return [CropPoint(0.0, 0.5)]
    shots = split_shots(duration, detect_cuts(video, scene_threshold))
    model = yunet_path(root)
    detector = cv2.FaceDetectorYN.create(str(model), "", (320, 320), TRACK_SCORE, 0.3, 5000)
    samples_by_shot = []
    for start, end in shots:
        times = sample_offsets(start, end)
        frames = grab_frames(video, times)
        samples_by_shot.append([(t, face_crop_x(detector, f, fraction)) for t, f in zip(times, frames)])
    return plan_from_shots(shots, samples_by_shot)
