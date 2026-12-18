"""Agent 2, Ingest: fetch the source, probe it, extract audio and transcribe with word timestamps."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from shorts.core import ffmpeg
from shorts.core.models import Job
from shorts.core.stage import Stage, StageContext, read_json, write_json_atomic, write_text_atomic


def fmt_srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(segments: list[dict[str, Any]]) -> str:
    """Segments as SRT text."""
    blocks = [f"{i}\n{fmt_srt_time(s['start'])} --> {fmt_srt_time(s['end'])}\n{s['text'].strip()}\n"
              for i, s in enumerate(segments, start=1)]
    return "\n".join(blocks)


def even_words(text: str, start: float, end: float) -> list[dict[str, Any]]:
    """Word timings spread evenly across a segment (used for subtitle files without word timing)."""
    words = text.split()
    if not words:
        return []
    step = (end - start) / len(words)
    return [{"start": round(start + i * step, 3), "end": round(start + (i + 1) * step, 3), "word": w, "prob": 1.0}
            for i, w in enumerate(words)]


def chunk_segments(segments: list[dict[str, Any]], chunk_minutes: float) -> list[dict[str, Any]]:
    """Split the transcript into ~chunk_minutes pieces, cutting only between segments."""
    limit = chunk_minutes * 60
    chunks: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []
    for seg in segments:
        if current and seg["end"] - current[0]["start"] > limit:
            chunks.append(current)
            current = []
        current.append(seg)
    if current:
        chunks.append(current)
    return [{"index": i, "start": c[0]["start"], "end": c[-1]["end"], "segment_ids": [s["id"] for s in c]}
            for i, c in enumerate(chunks)]


def load_subtitle_file(path: Path) -> list[dict[str, Any]]:
    """Segments from an .srt or .vtt file sitting next to the source."""
    import pysubs2
    subs = pysubs2.load(str(path))
    segments = []
    for event in subs:
        if event.is_comment:
            continue
        text = event.plaintext.replace("\n", " ").strip()
        if not text:
            continue
        start, end = event.start / 1000, event.end / 1000
        segments.append({"id": len(segments), "start": start, "end": end, "text": text, "words": even_words(text, start, end)})
    return segments


def pick_whisper(model: str, device: str) -> tuple[str, str, str]:
    """(model, device, compute_type) with `auto` resolved by checking for CUDA."""
    if device == "auto":
        try:
            import ctranslate2
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:  # noqa: BLE001 - any failure means no usable GPU
            device = "cpu"
    if model == "auto":
        model = "large-v3" if device == "cuda" else "small"
    return model, device, "float16" if device == "cuda" else "int8"


def read_wav_16k(path: Path):
    """The 16 kHz mono 16-bit WAV that Ingest extracts, as float32 samples in [-1, 1]."""
    import wave

    import numpy as np
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path.name}: expected 16 kHz mono 16-bit WAV")
        data = w.readframes(w.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(audio: Path, model_name: str, device: str, language: str | None) -> dict[str, Any]:
    """Run faster-whisper with word timestamps and VAD."""
    from faster_whisper import WhisperModel
    model = WhisperModel(model_name, device=device, compute_type="float16" if device == "cuda" else "int8")
    # Pass samples, not a path: faster-whisper's own decoder breaks on some PyAV versions.
    segs, info = model.transcribe(read_wav_16k(audio), word_timestamps=True, vad_filter=True, language=language or None)
    segments = []
    for seg in segs:
        words = [{"start": round(w.start, 3), "end": round(w.end, 3), "word": w.word.strip(), "prob": round(w.probability, 3)}
                 for w in (seg.words or []) if w.word.strip()]
        segments.append({"id": len(segments), "start": round(seg.start, 3), "end": round(seg.end, 3), "text": seg.text.strip(), "words": words})
    return {"language": info.language, "duration": info.duration, "segments": segments}


class IngestStage(Stage):
    name = "ingest"

    def run(self, job: Job, ctx: StageContext) -> None:
        s = ctx.settings
        folder = ctx.job_dir(job)
        self._check_disk(job, folder, s.ingest.min_free_gb)
        source = self._fetch(job, ctx, folder)
        info = ffmpeg.probe(source, self.name, job.id)
        if not info.has_audio:
            raise self.fail(job, "The source has no audio track.", "Shorts are made from speech; use a video with sound.")
        if info.duration < s.clip.min_seconds:
            raise self.fail(job, f"The source is only {info.duration:.1f}s long (minimum {s.clip.min_seconds}s).")
        if info.duration > s.ingest.max_source_minutes * 60:
            raise self.fail(job, f"The source is {info.duration/60:.0f} minutes long (limit {s.ingest.max_source_minutes}).",
                            "Raise ingest.max_source_minutes in config.yaml if this is intended.")
        write_json_atomic(folder / "probe.json", info.__dict__)

        audio = folder / "audio.wav"
        if ctx.force or not audio.exists():
            with self._atomic(audio) as tmp:
                ffmpeg.run(["-y", "-i", source, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", tmp], self.name, job.id)

        transcript_path = folder / "transcript.json"
        if ctx.force or not transcript_path.exists():
            transcript = self._transcribe(job, ctx, source, audio, info.duration)
            write_json_atomic(transcript_path, transcript)
            write_text_atomic(folder / "transcript.srt", to_srt(transcript["segments"]))
        transcript = read_json(transcript_path)
        if not transcript["segments"]:
            raise self.fail(job, "No speech was found in the source.", "Check the audio track, or try a larger whisper model.")
        write_json_atomic(folder / "chunks.json", chunk_segments(transcript["segments"], s.clip_selector.chunk_minutes))
        self.log.info("job %s: %d transcript segments, language %s", job.id, len(transcript["segments"]), transcript.get("language"))

    # -- steps --------------------------------------------------------------
    def _atomic(self, path: Path):
        from shorts.core.stage import atomic_path
        return atomic_path(path)

    def _check_disk(self, job: Job, folder: Path, min_gb: float) -> None:
        free = shutil.disk_usage(folder).free / 1e9
        if free < min_gb:
            raise self.fail(job, f"Only {free:.1f} GB of disk space is free (need {min_gb} GB).", "Free some space or lower ingest.min_free_gb.")

    def _fetch(self, job: Job, ctx: StageContext, folder: Path) -> Path:
        existing = sorted(folder.glob("source.*"))
        existing = [p for p in existing if p.suffix not in (".json", ".srt", ".vtt") and ".tmp" not in p.name]
        if existing and not ctx.force:
            return existing[0]
        if job.source_type == "local":
            src = Path(job.location)
            if not src.exists():
                raise self.fail(job, f"Source file {src} no longer exists.", "Put it back in the inbox or delete the job.")
            dest = folder / f"source{src.suffix.lower()}"
            if dest.exists():
                dest.unlink()
            try:
                os.link(src, dest)
            except OSError:
                shutil.copy2(src, dest)
            for ext in (".srt", ".vtt"):
                side = src.with_suffix(ext)
                if side.exists():
                    shutil.copy2(side, folder / f"source{ext}")
            return dest
        return self._download(job, folder)

    def _download(self, job: Job, folder: Path) -> Path:
        if shutil.which("yt-dlp") is None:
            raise self.fail(job, "yt-dlp is not installed.", "Run `uv sync`, which installs it, and run shorts through `uv run`.")
        cmd = ["yt-dlp", "-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/b[height<=1080]",
               "--merge-output-format", "mp4", "--write-info-json", "--no-playlist",
               "-o", str(folder / "source.%(ext)s"), job.location]
        self.log.debug("yt-dlp command: %s", " ".join(cmd))
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise self.fail(job, f"yt-dlp failed: {proc.stderr.strip()[-800:]}", "Check the URL and that you have rights to it; update yt-dlp.")
        info = folder / "source.info.json"
        if info.exists():
            info.rename(folder / "source_info.json")
        videos = [p for p in folder.glob("source.*") if p.suffix in (".mp4", ".mkv", ".webm", ".mov")]
        if not videos:
            raise self.fail(job, "yt-dlp finished but no video file was written.")
        return videos[0]

    def _transcribe(self, job: Job, ctx: StageContext, source: Path, audio: Path, duration: float) -> dict[str, Any]:
        for ext in (".srt", ".vtt"):
            side = source.with_suffix(ext)
            if side.exists():
                self.log.info("job %s: using existing subtitles %s instead of Whisper", job.id, side.name)
                return {"language": ctx.settings.channel.language, "duration": duration, "segments": load_subtitle_file(side), "source": "subtitles"}
        model, device, _ = pick_whisper(ctx.settings.ingest.whisper_model, ctx.settings.ingest.device)
        self.log.info("job %s: transcribing with faster-whisper %s on %s (this can take a while on CPU)", job.id, model, device)
        try:
            result = transcribe(audio, model, device, ctx.settings.channel.language)
        except Exception as exc:  # noqa: BLE001 - surface model download and decode errors clearly
            raise self.fail(job, f"Whisper transcription failed: {exc}",
                            "The first run downloads the model from Hugging Face; check your connection or try ingest.whisper_model: small.") from exc
        result["source"] = f"faster-whisper:{model}"
        return result


def load_transcript(folder: Path) -> dict[str, Any]:
    """The transcript.json Ingest wrote for a job."""
    return json.loads((folder / "transcript.json").read_text(encoding="utf-8"))
