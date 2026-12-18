import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from shorts.core import db
from shorts.stages.analyst import live_uploads, maybe_learn, pull, report, run_analyst
from shorts.stages.analyst.fetch import fetch_metrics, parse_report
from shorts.stages.analyst.learn import Lessons, keyword_bonus, load_bonus, write_notes
from shorts.stages.analyst.performance import performance_score, reach_score, report_rows
from tests.conftest import FakeLLM

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "youtube_analytics_report.json").read_text())
TODAY = date(2026, 12, 18)


class FakeAnalytics:
    """Stands in for the youtubeAnalytics v2 client and replays a recorded reports.query response."""

    def __init__(self, response=FIXTURE):
        self.response = response
        self.queries: list[dict] = []

    def reports(self):
        return self

    def query(self, **kw):
        self.queries.append(kw)
        ids = set(kw["filters"].removeprefix("video==").split(","))
        rows = [r for r in self.response["rows"] if r[0] in ids]
        self._out = {**self.response, "rows": rows}
        return self

    def execute(self):
        return self._out


def upload(conn, video_id, uploaded_at, title="t", start=0.0, end=30.0, status="uploaded", hook="hook"):
    job = conn.execute("SELECT id FROM jobs LIMIT 1").fetchone()
    job_id = job["id"] if job else db.add_source_and_job(conn, "k", "inbox", "local", "/x.mp4", "own")
    clip = db.add_clip(conn, job_id, start, end, 0.8, "reason", hook, "llm")
    db.update_clip(conn, clip, title=title, status="uploaded")
    db.add_upload(conn, clip, video_id, f"https://youtube.com/shorts/{video_id}", "private", None, status)
    conn.execute("UPDATE uploads SET uploaded_at=? WHERE clip_id=?", (uploaded_at, clip))
    conn.commit()
    return clip


def test_parse_recorded_report():
    out = parse_report(FIXTURE)
    assert out["vidA"] == {"views": 4000, "avg_view_duration_s": 31, "avg_view_pct": 88.6, "likes": 210, "comments": 14, "subs_gained": 9}
    assert set(out) == {"vidA", "vidB", "vidC"}


def test_fetch_fills_zeros_and_batches():
    client = FakeAnalytics()
    out = fetch_metrics(client, ["vidA", "vidZ"], "2026-12-01", "2026-12-18")
    assert out["vidZ"]["views"] == 0 and out["vidA"]["views"] == 4000
    q = client.queries[0]
    assert q["ids"] == "channel==MINE" and q["dimensions"] == "video" and q["filters"] == "video==vidA,vidZ"
    assert "averageViewPercentage" in q["metrics"] and q["sort"] == "-views"
    many = [f"v{i}" for i in range(450)]
    client = FakeAnalytics()
    fetch_metrics(client, many, "2026-12-01", "2026-12-18")
    assert [q["maxResults"] for q in client.queries] == [200, 200, 50]


def test_score_math():
    assert reach_score(1000, 1000) == 0.5
    assert reach_score(4000, 1000) == 1.0
    assert reach_score(250, 1000) == 0.0
    assert reach_score(2000, 1000) == pytest.approx(0.75)
    assert reach_score(0, 1000) == 0.0
    assert reach_score(10, 0) == 1.0
    assert performance_score(1000, 50, 1000) == 0.5
    assert performance_score(4000, 130, 1000) == 1.0  # looping Shorts can pass 100%; capped
    assert performance_score(None, None, 1000) == 0.0


def test_pull_only_measures_shorts_in_the_age_window(conn, settings):
    upload(conn, "vidA", "2026-12-10T12:00:00+00:00")        # 8 days: measured
    upload(conn, "vidB", "2026-12-17T12:00:00+00:00")        # 1 day: too new
    upload(conn, "vidC", "2026-10-01T12:00:00+00:00")        # 78 days: done
    upload(conn, "dry", "2026-12-10T12:00:00+00:00", status="dry_run")  # never uploaded
    client = FakeAnalytics()
    assert pull(settings, conn, client, TODAY) == 1
    assert client.queries[0]["startDate"] == "2026-12-10" and client.queries[0]["endDate"] == "2026-12-18"
    rows = conn.execute("SELECT video_id, snapshot_date, views FROM analytics").fetchall()
    assert [tuple(r) for r in rows] == [("vidA", "2026-12-18", 4000)]
    # a second pull the same day replaces the snapshot instead of adding one
    pull(settings, conn, FakeAnalytics({**FIXTURE, "rows": [["vidA", 4100, 31, 88.0, 211, 14, 9]]}), TODAY)
    assert conn.execute("SELECT COUNT(*) n, MAX(views) v FROM analytics").fetchone()[:] == (1, 4100)


def test_scheduled_short_counts_from_its_publish_day(conn, settings):
    clip = upload(conn, "vidA", "2026-12-01T12:00:00+00:00")
    conn.execute("UPDATE uploads SET publish_at='2026-12-17T14:00:00Z' WHERE clip_id=?", (clip,))
    assert live_uploads(conn)[0]["live"] == date(2026, 12, 17)
    assert pull(settings, conn, FakeAnalytics(), TODAY) == 0


def test_report_ranks_by_performance(conn, settings):
    for v in ("vidA", "vidB", "vidC"):
        upload(conn, v, "2026-12-10T12:00:00+00:00", title=f"title {v}")
    pull(settings, conn, FakeAnalytics(), TODAY)
    rows = report(conn)
    assert [r["video_id"] for r in rows] == ["vidA", "vidB", "vidC"]
    assert rows[1]["vs_median"] == 1.0 and rows[0]["performance"] > 0.9


def test_learned_notes_are_versioned(tmp_path):
    for i in range(8):
        write_notes(tmp_path, Lessons(notes=[f"Favour lesson {i}"], keyword_bonus={"Money": 0.5, "sleep": -0.02}),
                    measured=20 + i, keep=5, cap=0.1, now=datetime(2026, 12, 1 + i, tzinfo=timezone.utc))
    notes = (tmp_path / "learned_notes.md").read_text()
    assert "Favour lesson 7" in notes and "27 of this channel's Shorts" in notes
    history = sorted((tmp_path / "learned_notes_history").glob("*.md"))
    assert len(history) == 5 and "lesson 6" in history[-1].read_text()
    assert load_bonus(tmp_path) == {"money": 0.1, "sleep": -0.02}


def test_keyword_bonus_is_capped_and_whole_word():
    bonus = {"money": 0.08, "habit": 0.05, "diet": -0.1}
    assert keyword_bonus("How money habits work", bonus, 0.1) == 0.08  # "habits" is not "habit"
    assert keyword_bonus("money and a habit", bonus, 0.1) == 0.1
    assert keyword_bonus("the diet myth", bonus, 0.1) == -0.1
    assert keyword_bonus("nothing here", bonus, 0.1) == 0.0


def test_learn_every_n_and_feeds_the_score_prompt(conn, settings):
    for v in ("vidA", "vidB", "vidC"):
        upload(conn, v, "2026-12-10T12:00:00+00:00", title=f"title {v}")
    pull(settings, conn, FakeAnalytics(), TODAY)
    seen = {}

    def reply(variables):
        seen.update(variables)
        return {"notes": ["Favour clips that open on a number"], "keyword_bonus": {"duck": 0.07}}
    llm = FakeLLM({"learn": reply})
    settings.analyst.learn_every = 3
    assert maybe_learn(settings, conn, llm) is True
    assert seen["best"][0]["title"] == "title vidA" and seen["worst"][0]["title"] == "title vidC"
    assert maybe_learn(settings, conn, llm) is False  # nothing new since
    assert llm.calls == ["learn"]

    from shorts.stages.clip_selector.schemas import LocatedTopic
    from shorts.stages.clip_selector.score import score_candidates
    located = [LocatedTopic(title="The dead duck", start_time=0, end_time=30)]
    segments = [{"start": 0, "end": 30, "text": "A duck hit the window."}]
    prompt = {}

    def score(variables):
        prompt.update(variables)
        return [{"index": 0, "final_score": 0.8, "reason": "r"}]
    out = score_candidates(FakeLLM({"score": score}), located, segments, settings, 1, conn=conn)
    assert out[0].score == pytest.approx(0.87)
    assert "Favour clips that open on a number" in prompt["learned_notes"]
    assert "Best performers" in prompt["learned_notes"]


def test_run_analyst_summary(conn, settings):
    upload(conn, "vidA", "2026-12-10T12:00:00+00:00")
    out = run_analyst(settings, conn, client=FakeAnalytics(), llm=FakeLLM({}), today=TODAY)
    assert out == {"measured": 1, "tracked": 1, "learned": False}
    assert db.get_meta(conn, "last_pull") == "2026-12-18"


def test_old_token_without_analytics_scope_asks_to_sign_in_again(settings):
    from shorts.core.errors import StageError
    from shorts.stages.analyst.fetch import analytics_client
    settings.secrets_dir.mkdir(parents=True, exist_ok=True)
    (settings.secrets_dir / "token.json").write_text(json.dumps({
        "token": "x", "refresh_token": "r", "client_id": "c", "client_secret": "s",
        "scopes": ["https://www.googleapis.com/auth/youtube.upload"], "expiry": "2099-01-01T00:00:00Z"}))
    with pytest.raises(StageError, match="doesn't allow this yet"):
        analytics_client(settings)
