import pysubs2
import pytest

from shorts.core import db, ffmpeg
from shorts.core.stage import execute
from shorts.stages.editor import EditorStage
from shorts.stages.editor.captions import build_ass, caption_coverage, group_words
from shorts.stages.editor.cut import keep_ranges, retime
from shorts.stages.editor.reframe import (CropPoint, crop_expression, crop_x_for_center, ema, frame_shot,
                                          plan_from_shots, split_shots, window_fraction)
from tests.test_clip_selector import prepared_job


def test_window_fraction_and_center():
    f = window_fraction(1920, 1080, 1080, 1920)
    assert f == pytest.approx(0.3164, abs=1e-3)
    assert crop_x_for_center(0.5, f) == pytest.approx(0.5)
    assert crop_x_for_center(0.0, f) == 0.0 and crop_x_for_center(1.0, f) == 1.0


def test_ema_smooths_jumps():
    smoothed = ema([0.2, 0.2, 0.8, 0.8, 0.8])
    assert smoothed[2] == pytest.approx(0.5)
    assert smoothed[-1] > 0.7


def test_still_face_gets_fixed_crop():
    samples = [(t, 0.40 + (0.01 if t % 2 else 0)) for t in range(0, 10)]
    plan = frame_shot(samples, 0.0, 10.0)
    assert len(plan) == 1 and plan[0].crop_x == pytest.approx(0.405, abs=0.01)


def test_moving_face_is_followed_smoothly():
    samples = [(float(t), 0.2 if t < 5 else 0.8) for t in range(12)]
    plan = frame_shot(samples, 0.0, 12.0)
    assert plan[0].crop_x == pytest.approx(0.2)
    assert len(plan) >= 2 and plan[-1].crop_x > 0.6
    assert all(p.ease > 0 for p in plan[1:])  # glides, no jump


def test_no_face_centres():
    assert frame_shot([(0.0, None), (1.0, None), (2.0, 0.3)], 0.0, 3.0)[0].crop_x == 0.5


def test_plan_hard_switch_at_shot_cut():
    shots = split_shots(10.0, [4.0])
    plan = plan_from_shots(shots, [[(1.0, 0.2), (2.0, 0.2)], [(5.0, 0.8), (6.0, 0.8)]])
    assert [(p.start, p.crop_x, p.ease) for p in plan] == [(0.0, 0.2, 0.0), (4.0, 0.8, 0.0)]
    assert crop_expression(plan) == "if(lt(t,3.994),0.2,0.8)"


def test_keep_ranges_and_retime():
    words = [{"start": 0.0, "end": 0.5, "word": "a"}, {"start": 0.6, "end": 1.0, "word": "b"},
             {"start": 3.0, "end": 3.5, "word": "c"}]
    ranges = keep_ranges(words, 4.0, max_pause=0.6)
    assert ranges == [(0.0, 1.15), (2.85, 4.0)]
    re = retime(words, ranges)
    assert re[2]["start"] == pytest.approx(3.0 - 1.7)


def test_captions_highlight_and_cover(tmp_path, settings):
    words = [{"start": i * 0.4, "end": i * 0.4 + 0.35, "word": f"w{i}"} for i in range(10)]
    assert [len(g) for g in group_words(words, 3)] == [3, 3, 3, 1]
    path = tmp_path / "c.ass"
    subs = build_ass(words, settings.editor.captions, path, hook_text="Big hook", hook_seconds=2.5)
    caption_events = [e for e in subs if e.style == "Caption"]
    assert len(caption_events) == 10 and "\\c&H00E5FF&" in caption_events[0].text
    assert any(e.style == "Hook" for e in subs)
    assert caption_coverage(path, words) == 1.0
    assert pysubs2.load(str(path)).info["PlayResY"] == "1920"


def test_editor_renders_valid_short_and_skips_rerun(ctx, conn, settings):
    job = prepared_job(ctx, conn, settings, seconds=40)
    clip_id = db.add_clip(conn, job.id, 3.1, 21.8, 0.9, "r", "Hook line here", "llm")
    execute(EditorStage(), job, ctx)
    clip = db.get_clip(conn, clip_id)
    assert clip.status == "rendered"
    info = ffmpeg.probe(clip.render_path)
    assert (info.width, info.height) == (1080, 1920) and info.has_audio
    assert 15 <= info.duration <= 60
    out = settings.job_dir(job.id) / "renders" / f"{clip_id}.mp4"
    assert out.with_suffix(".json").exists()
    mtime = out.stat().st_mtime_ns
    ctx.force = False
    EditorStage().run(job, ctx)  # finished renders are skipped
    assert out.stat().st_mtime_ns == mtime
    # a caption style change plus --force re-renders without any LLM
    settings.editor.captions.size = 90
    ctx.force = True
    ctx.llm = object()  # would explode if used
    EditorStage().run(job, ctx)
    assert out.stat().st_mtime_ns != mtime
