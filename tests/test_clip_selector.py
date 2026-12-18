import pytest

from shorts.core import db
from shorts.core.stage import execute, read_json
from shorts.stages.clip_selector import ClipSelectorStage
from shorts.stages.clip_selector.fallback import pick_windows
from shorts.stages.clip_selector.refine import Candidate, refine
from shorts.stages.ingest import IngestStage
from shorts.stages.scout import run_scout
from tests.conftest import FakeLLM, make_video, write_srt

# 20 segments, 4 s apart: [0.1,3.8], [4.1,7.8], ...
SEGS = [{"id": i, "start": round(i * 4 + 0.1, 3), "end": round(i * 4 + 3.8, 3), "text": f"s{i}"} for i in range(20)]
ARGS = dict(min_s=15, max_s=30, snap_window=2.0, min_score=0.7, max_clips=3)


@pytest.mark.parametrize("name,cands,expected", [
    ("snaps to segment edges", [Candidate(4.6, 23.0, 0.9)], [(4.1, 23.8)]),
    ("short clip is extended", [Candidate(8.1, 15.8, 0.9)], [(8.1, 23.8)]),
    ("long clip is trimmed", [Candidate(0.1, 47.8, 0.9)], [(0.1, 27.8)]),
    ("below threshold dropped", [Candidate(0.1, 19.8, 0.5)], []),
    ("overlap keeps the better one", [Candidate(0.1, 19.8, 0.8), Candidate(4.1, 23.8, 0.95)], [(4.1, 23.8)]),
    ("small overlap keeps both", [Candidate(0.1, 19.8, 0.8), Candidate(16.1, 35.8, 0.9)], [(16.1, 35.8), (0.1, 19.8)]),
    ("max clips", [Candidate(s, s + 19.7, 0.9 - s / 1000) for s in (0.1, 20.1, 40.1, 60.1)], [(0.1, 19.8), (20.1, 39.8), (40.1, 59.8)]),
    ("inverted times dropped", [Candidate(20.0, 10.0, 0.9)], []),
])
def test_refine(name, cands, expected):
    got = [(c.start, c.end) for c in refine(cands, SEGS, **ARGS)]
    assert got == expected, name


def test_short_clip_with_big_gap_is_dropped():
    segs = [{"id": 0, "start": 0.0, "end": 5.0, "text": "a"}, {"id": 1, "start": 9.0, "end": 30.0, "text": "b"}]
    assert refine([Candidate(0.0, 5.0, 0.9)], segs, **ARGS) == []


def test_fallback_prefers_dense_loud_speech():
    import numpy as np
    segs = [{"id": 0, "start": 0, "end": 60, "text": "", "words": []},
            {"id": 1, "start": 60, "end": 90, "text": "", "words": [{"start": 60 + i * 0.3, "end": 60 + i * 0.3 + 0.2, "word": "w"} for i in range(100)]}]
    loud = np.full(120, -40.0)
    loud[60:90] = -15.0
    picks = pick_windows(segs, loud, 120, min_s=15, max_s=30, count=1)
    assert 55 <= picks[0].start <= 65
    assert picks[0].selected_by == "fallback"


def prepared_job(ctx, conn, settings, seconds=60):
    video = make_video(settings.data_dir / "inbox" / "talk.mp4", seconds=seconds)
    write_srt(video.with_suffix(".srt"), seconds)
    run_scout(settings, conn)
    job = db.list_jobs(conn)[0]
    execute(IngestStage(), job, ctx)
    return job


def test_selector_with_mocked_llm(ctx, conn, settings):
    job = prepared_job(ctx, conn, settings)
    ctx.llm = FakeLLM({
        "topics": [{"title": "Habits", "key_points": ["a"], "approx_start": 3, "approx_end": 30}],
        "locate": [{"title": "Habits", "start_time": "00:00:03,400", "end_time": 28.5}],
        "score": [{"index": 0, "final_score": 0.88, "reason": "Strong hook and clear payoff for viewers who want better habits today.", "hook_line": "This is sentence number 2"}],
    })
    execute(ClipSelectorStage(), job, ctx)
    clips = db.list_clips(conn, job.id)
    assert len(clips) == 1
    c = clips[0]
    assert (c.start_s, c.end_s) == (3.1, 29.8)  # snapped to the SRT cues
    assert c.selected_by == "llm" and c.score == 0.88
    assert read_json(settings.job_dir(job.id) / "clips.json")[0]["clip_id"] == c.id


def test_selector_falls_back_without_api_key(ctx, conn, settings):
    job = prepared_job(ctx, conn, settings)
    execute(ClipSelectorStage(), job, ctx)  # no key -> LLM fails -> fallback
    clips = db.list_clips(conn, job.id)
    assert clips and all(c.selected_by == "fallback" for c in clips)
    assert all(15 <= c.duration <= 60 for c in clips)


def test_engagement_signals_and_performance_notes(conn):
    from shorts.core import db
    from shorts.stages.clip_selector.schemas import ScoredClip
    from shorts.stages.clip_selector.score import performance_notes
    s = ScoredClip.model_validate({"index": 0, "final_score": 0.8, "reason": "r", "signals": {"hook": 12, "payoff": "7", "bad": "x"}})
    assert s.signals == {"hook": 10.0, "payoff": 7.0}
    assert ScoredClip.model_validate({"index": 0, "final_score": 0.8, "reason": "r"}).signals == {}
    assert performance_notes(conn) == ""
    job = db.add_source_and_job(conn, "k", "inbox", "local", "/x.mp4", "own")
    for i, pct in enumerate([80.0, 20.0]):
        clip = db.add_clip(conn, job, 0, 30, 0.9, "r", f"hook {i}", "llm")
        db.update_clip(conn, clip, title=f"title {i}")
        db.add_upload(conn, clip, f"vid{i}", None, "private", None, "uploaded")
        conn.execute("INSERT INTO analytics(video_id, snapshot_date, views, avg_view_pct) VALUES (?,?,?,?)", (f"vid{i}", "2026-12-16", 1000, pct))
    notes = performance_notes(conn)
    assert notes.index("title 0") < notes.index("Weakest") < notes.index("title 1")
