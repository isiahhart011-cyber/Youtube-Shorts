import json
from pathlib import Path

import pytest

from shorts.core import db
from shorts.core.errors import StageError
from shorts.core.stage import execute, read_json
from shorts.stages.ingest import IngestStage, chunk_segments, to_srt
from shorts.stages.scout import canonical_url_key, parse_channel_listing, run_scout
from tests.conftest import make_video, write_srt

FIXTURE = Path(__file__).parent / "fixtures" / "channel_listing.jsonl"


def test_scout_creates_one_job_then_none(settings, conn, tmp_path):
    make_video(settings.data_dir / "inbox" / "talk.mp4", seconds=3)
    assert len(run_scout(settings, conn)) == 1
    assert run_scout(settings, conn) == []
    assert len(db.list_jobs(conn)) == 1


def test_scout_respects_max_new_jobs(settings, conn):
    for i in range(5):
        make_video(settings.data_dir / "inbox" / f"v{i}.mp4", seconds=1, freq=300 + i * 100)
    assert len(run_scout(settings, conn)) == 3


def test_scout_refuses_source_without_rights(settings, conn):
    settings.sources[0].rights = None
    with pytest.raises(StageError) as err:
        run_scout(settings, conn)
    assert "rights" in err.value.message and "config" in err.value.hint


def test_channel_listing_from_recorded_fixture(settings):
    from shorts.core.config import SourceConfig
    src = SourceConfig(type="youtube_channel", name="c", rights="own", url="https://youtube.com/@x",
                       min_duration_s=600, published_after="2026-01-01")
    found = parse_channel_listing(FIXTURE.read_text(), src)
    assert [f.key for f in found] == ["youtube:AAAAAAAAAA1"]
    assert found[0].location == "https://www.youtube.com/watch?v=AAAAAAAAAA1"


def test_canonical_url_key():
    assert canonical_url_key("https://youtu.be/dQw4w9WgXcQ?t=3") == "youtube:dQw4w9WgXcQ"
    assert canonical_url_key("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=x") == "youtube:dQw4w9WgXcQ"
    assert canonical_url_key("https://example.com/v.mp4") == "url:https://example.com/v.mp4"


def test_chunking_cuts_between_segments():
    segs = [{"id": i, "start": i * 60.0, "end": i * 60.0 + 50, "text": "x"} for i in range(60)]
    chunks = chunk_segments(segs, 25)
    assert len(chunks) == 3
    assert chunks[0]["segment_ids"][-1] + 1 == chunks[1]["segment_ids"][0]
    assert all(c["end"] - c["start"] <= 25 * 60 for c in chunks)


def test_ingest_with_sidecar_subtitles(ctx, conn, settings):
    video = make_video(settings.data_dir / "inbox" / "talk.mp4", seconds=20)
    write_srt(video.with_suffix(".srt"), 20)
    run_scout(settings, conn)
    job = db.list_jobs(conn)[0]
    assert execute(IngestStage(), job, ctx) == "done"
    folder = settings.job_dir(job.id)
    transcript = read_json(folder / "transcript.json")
    assert transcript["source"] == "subtitles"
    assert transcript["segments"][0]["words"][0]["word"] == "This"
    assert (folder / "audio.wav").exists() and (folder / "transcript.srt").exists()
    assert read_json(folder / "chunks.json")[0]["index"] == 0
    # rerun skips; --force redoes
    assert execute(IngestStage(), job, ctx) == "skipped"
    mtime = (folder / "audio.wav").stat().st_mtime_ns
    ctx.force = True
    assert execute(IngestStage(), job, ctx) == "done"
    assert (folder / "audio.wav").stat().st_mtime_ns != mtime


def test_ingest_rejects_video_without_audio(ctx, conn, settings):
    make_video(settings.data_dir / "inbox" / "silent.mp4", seconds=20, audio=False)
    run_scout(settings, conn)
    job = db.list_jobs(conn)[0]
    with pytest.raises(StageError, match="no audio"):
        execute(IngestStage(), job, ctx)


def test_srt_format():
    assert to_srt([{"start": 1.5, "end": 3661.25, "text": " hi "}]) == "1\n00:00:01,500 --> 01:01:01,250\nhi\n"
