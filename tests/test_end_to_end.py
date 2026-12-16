"""One video through every stage with a fake LLM, the approval gate and a dry-run upload."""
from shorts.core import db
from shorts.pipeline import run_pipeline
from shorts.stages.reviewer.gate import approve
from tests.conftest import FakeLLM, make_video, write_srt


def fake_llm():
    return FakeLLM({
        "topics": [{"title": "Habits", "key_points": ["a"], "approx_start": 3, "approx_end": 25}],
        "locate": [{"title": "Habits", "start_time": 3.1, "end_time": 23.8}],
        "score": [{"index": 0, "final_score": 0.9, "reason": "A complete thought with a strong opening line that works without the rest of the talk.", "hook_line": "Build better habits"}],
        "metadata": {"title": "The habit rule that actually sticks", "description": "One simple habit rule.\nFrom our long talk.",
                     "hashtags": ["#Shorts", "#habits", "#selfimprovement"], "title_alternatives": ["Habits over willpower", "Why rules fail"]},
        "review": {"verdict": "pass", "issues": [], "suggested_title": None},
    })


def test_full_pipeline(settings, conn, monkeypatch):
    video = make_video(settings.data_dir / "inbox" / "talk.mp4", seconds=40)
    write_srt(video.with_suffix(".srt"), 40)
    llm = fake_llm()
    monkeypatch.setattr("shorts.core.stage.StageContext.get_llm", lambda self, job=None: llm)
    results = run_pipeline(settings, conn=conn)
    assert results == {1: True}
    clips = db.list_clips(conn, 1)
    assert len(clips) == 1
    c = clips[0]
    assert c.status == "pending_review", c.checks
    assert c.title == "The habit rule that actually sticks"
    assert c.thumb_path and c.render_path
    failed = {k: v for k, v in c.check_results.items() if not v["ok"]}
    assert failed == {}, failed
    approve(conn, c.id)
    run_pipeline(settings, conn=conn)  # done job: only the Poster runs again
    up = conn.execute("SELECT status FROM uploads WHERE clip_id=?", (c.id,)).fetchone()
    assert up["status"] == "dry_run"
    assert llm.calls.count("topics") == 1  # nothing upstream re-ran
