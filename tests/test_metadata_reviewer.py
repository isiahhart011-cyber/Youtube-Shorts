import json

import numpy as np
import pytest

from shorts.core import db
from shorts.core.models import Clip
from shorts.stages.metadata import Metadata, pick_thumbnail_frame, sanitize, validate
from shorts.stages.reviewer import checks
from shorts.stages.reviewer.gate import approve, decide, edit, reject, use_alternative
from tests.conftest import make_video

GOOD = Metadata(title="Why habits beat willpower", description="A short summary.\nMore context.",
                hashtags=["#Shorts", "#habits", "#health"])


def test_good_metadata_passes():
    assert validate(GOOD) == []


@pytest.mark.parametrize("change,needle", [
    ({"title": "x" * 101}, "1-100"),
    ({"title": ""}, "1-100"),
    ({"title": "WHY HABITS BEAT WILLPOWER"}, "ALL CAPS"),
    ({"hashtags": ["#habits", "#a", "#b"]}, "#Shorts"),
    ({"hashtags": ["#Shorts"]}, "3 to 5"),
    ({"description": "<b>bold</b> summary"}, "< or >"),
    ({"description": "x" * 5000}, "5,000"),
])
def test_metadata_rules(change, needle):
    meta = GOOD.model_copy(update=change)
    assert any(needle in e for e in validate(meta))


def test_sanitize_fixes_brackets_and_adds_shorts():
    meta = sanitize(Metadata(title="A <great> title", description="d > e", hashtags=["habits", "#Health tips", "#habits"]))
    assert meta.title == "A great title" and meta.description == "d  e"
    assert meta.hashtags == ["#Shorts", "#habits", "#Healthtips"]


def test_thumbnail_picks_sharp_frame():
    import cv2
    rng = np.random.default_rng(0)
    sharp = (rng.random((120, 120, 3)) * 255).astype(np.uint8)
    blurred = cv2.GaussianBlur(sharp, (21, 21), 8)
    assert pick_thumbnail_frame([blurred, blurred, sharp, blurred]) == 2
    assert pick_thumbnail_frame([blurred, sharp], has_face=[False, True]) == 1


def clip(**kw) -> Clip:
    base = dict(id=1, job_id=1, start_s=4.1, end_s=23.8, title=GOOD.title, description=GOOD.description,
                hashtags=json.dumps(GOOD.hashtags), status="described")
    base.update(kw)
    return Clip(**base)


SEGS = [{"id": i, "start": round(i * 4 + 0.1, 3), "end": round(i * 4 + 3.8, 3), "text": "x"} for i in range(10)]


def test_check_file_catches_wrong_size_and_length(tmp_path):
    bad = make_video(tmp_path / "landscape.mp4", seconds=5)
    r = checks.check_file(bad, 15, 60)
    assert not r["ok"] and "1080x1920" in r["detail"] and "outside" in r["detail"]
    silent = make_video(tmp_path / "silent.mp4", seconds=16, size="1080x1920", audio=False)
    assert "no audio" in checks.check_file(silent, 15, 60)["detail"]


def test_check_black_video(tmp_path):
    black = make_video(tmp_path / "black.mp4", seconds=4, size="320x568", color="black")
    r = checks.check_black_frozen(black)
    assert not r["ok"] and "black" in r["detail"]


def test_check_loudness_flags_quiet_audio(tmp_path):
    quiet = make_video(tmp_path / "q.mp4", seconds=4)  # a plain sine is about -21 LUFS
    assert not checks.check_loudness(quiet, -14)["ok"]


def test_check_edges():
    assert checks.check_edges(clip(), SEGS)["ok"]
    r = checks.check_edges(clip(start_s=5.5, end_s=21.5), SEGS)
    assert not r["ok"] and "starts mid-sentence" in r["detail"] and "ends mid-sentence" in r["detail"]


def test_check_metadata_and_duplicates():
    assert checks.check_metadata(clip())["ok"]
    assert not checks.check_metadata(clip(hashtags=json.dumps(["#a", "#b", "#c"])))["ok"]
    other = clip(id=2, status="approved", start_s=5.0, end_s=22.0)
    assert not checks.check_duplicates(clip(), [other])["ok"]
    assert checks.check_duplicates(clip(), [clip(id=3, status="rejected")])["ok"]


def test_check_captions_missing_file(tmp_path):
    assert not checks.check_captions(tmp_path / "none.ass", tmp_path / "none.json")["ok"]


@pytest.mark.parametrize("all_ok,verdict,auto,expected", [
    (True, "pass", False, "pending_review"),
    (True, "pass", True, "approved"),
    (True, "warn", True, "pending_review"),
    (True, "fail", True, "rejected_auto"),
    (False, "pass", True, "rejected_auto"),
])
def test_gate_decide(all_ok, verdict, auto, expected):
    results = {"file": {"ok": True, "detail": ""}, "edges": {"ok": all_ok, "detail": ""}}
    assert decide(results, verdict, auto) == expected


def test_gate_actions(conn):
    job = db.add_source_and_job(conn, "k", "inbox", "local", "/x.mp4", "own")
    cid = db.add_clip(conn, job, 0, 20, 0.9, "r", "h", "llm")
    db.update_clip(conn, cid, title="Old", title_alternatives=json.dumps(["Alt one", "Alt two"]), status="pending_review")
    edit(conn, cid, title="New <title>")
    assert db.get_clip(conn, cid).title == "New title"
    assert use_alternative(conn, cid, 1) == "Alt two"
    approve(conn, cid)
    c = db.get_clip(conn, cid)
    assert c.status == "approved" and c.reviewed_at
    reject(conn, cid, "off topic")
    assert db.get_clip(conn, cid).review_note == "off topic"
