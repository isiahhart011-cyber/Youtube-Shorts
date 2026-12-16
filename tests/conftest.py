"""Shared fixtures. Test videos are generated with FFmpeg, so no binaries live in the repo."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from shorts.core import db
from shorts.core.config import load_config
from shorts.core.stage import StageContext

REPO = Path(__file__).resolve().parents[1]


def make_video(path: Path, seconds: float = 10, size: str = "1280x720", color: str | None = None,
               audio: bool = True, freq: int = 440) -> Path:
    """A test video: testsrc (or a solid colour) plus a sine tone."""
    src = f"color=c={color}:s={size}:r=30:d={seconds}" if color else f"testsrc=size={size}:rate=30:duration={seconds}"
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", src]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    cmd += ["-c:a", "aac", "-shortest"] if audio else ["-an"]
    cmd.append(str(path))
    subprocess.run(cmd, check=True)
    return path


def write_srt(path: Path, seconds: float, line_s: float = 3.0) -> Path:
    """A sidecar subtitle file with one numbered sentence every `line_s` seconds."""
    from shorts.stages.ingest import fmt_srt_time
    blocks, t, i = [], 0.0, 1
    while t + line_s <= seconds + 1e-6:
        blocks.append(f"{i}\n{fmt_srt_time(t + 0.1)} --> {fmt_srt_time(t + line_s - 0.2)}\n"
                      f"This is sentence number {i} about building better habits.\n")
        t += line_s
        i += 1
    path.write_text("\n".join(blocks), encoding="utf-8")
    return path


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A throwaway project folder with the repo's config and prompts."""
    (tmp_path / "config").mkdir()
    shutil.copytree(REPO / "config" / "prompts", tmp_path / "config" / "prompts")
    cfg = yaml.safe_load((REPO / "config" / "config.yaml").read_text())
    cfg["scout"]["settle_seconds"] = 0
    cfg["editor"]["preset"] = "ultrafast"
    (tmp_path / "config" / "config.yaml").write_text(yaml.safe_dump(cfg))
    (tmp_path / "data" / "inbox").mkdir(parents=True)
    models = REPO / "assets" / "models"
    (tmp_path / "assets" / "models").mkdir(parents=True)
    for onnx in models.glob("*.onnx"):
        shutil.copy(onnx, tmp_path / "assets" / "models" / onnx.name)
    return tmp_path


@pytest.fixture
def settings(project: Path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return load_config(project / "config" / "config.yaml")


@pytest.fixture
def conn(settings):
    c = db.connect(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def ctx(settings, conn):
    return StageContext(settings=settings, conn=conn)


class FakeLLM:
    """Stands in for Claude: returns canned JSON per prompt name."""

    def __init__(self, replies: dict):
        self.replies = replies
        self.calls: list[str] = []

    def call_json(self, prompt_name, variables, schema, job_id=None, cache_dir=None):
        from pydantic import TypeAdapter
        self.calls.append(prompt_name)
        reply = self.replies[prompt_name]
        value = reply(variables) if callable(reply) else reply
        return TypeAdapter(schema).validate_python(value)
