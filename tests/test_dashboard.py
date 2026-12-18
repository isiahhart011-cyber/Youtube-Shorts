"""Eddie the Editor dashboard: API endpoints and the background runner, with a fake LLM and no network."""
import pytest
from fastapi.testclient import TestClient

from shorts.core import db
from shorts.dashboard.server import create_app
from tests.conftest import make_video, write_srt
from tests.test_end_to_end import fake_llm


@pytest.fixture
def client(settings, monkeypatch):
    llm = fake_llm()
    monkeypatch.setattr("shorts.core.stage.StageContext.get_llm", lambda self, job=None: llm)
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


def local_job(settings) -> int:
    video = make_video(settings.data_dir / "inbox" / "talk.mp4", seconds=40)
    write_srt(video.with_suffix(".srt"), 40)
    conn = db.connect(settings.db_path)
    try:
        return db.add_source_and_job(conn, "file:test", "inbox", "local", str(video), "own")
    finally:
        conn.close()


def test_page_and_health(client):
    page = client.get("/")
    assert page.status_code == 200 and "Eddie" in page.text
    h = client.get("/api/health").json()
    assert h["mode"] == "live" and h["poster"] == "dry run"
    assert [a["id"] for a in h["agents"]] == h["stages"]


def test_new_job_validates_url_and_rights(client):
    assert client.post("/api/jobs", json={"url": "not a link", "rights": "own"}).status_code == 422
    assert client.post("/api/jobs", json={"url": "https://youtu.be/abcdefghijk", "rights": "stolen"}).status_code == 422


def test_url_job_is_deduplicated(client, settings, monkeypatch):
    runner = client.app.state.runner
    monkeypatch.setattr(runner, "submit", lambda task: None)  # don't download anything
    first = client.post("/api/jobs", json={"url": "https://www.youtube.com/watch?v=abcdefghijk", "rights": "own"}).json()
    again = client.post("/api/jobs", json={"url": "https://youtu.be/abcdefghijk", "rights": "own"}).json()
    assert first["created"] and not again["created"] and first["job_id"] == again["job_id"]


def test_dashboard_runs_pipeline_review_and_post(client, settings):
    job_id = local_job(settings)
    assert client.post(f"/api/jobs/{job_id}/run", json={"until": "reviewer"}).json() == {"queued": True}
    client.app.state.runner.wait_idle(timeout=180)

    state = client.get("/api/state").json()
    job = state["jobs"][0]
    assert job["id"] == job_id and job["stages"]["reviewer"] == "done", job
    clip = job["clips"][0]
    assert clip["status"] == "pending_review" and clip["video_url"]
    assert client.get(clip["video_url"]).status_code == 200
    assert clip["has_captions"]
    caps = client.get(f"/api/clips/{clip['id']}/captions").json()
    assert caps["lines"] and "habits" in caps["text"].lower()
    assert all(0 <= l["start"] <= l["end"] <= clip["duration"] + 1 for l in caps["lines"])
    srt = client.get(f"/media/clips/{clip['id']}/captions.srt")
    assert srt.status_code == 200 and "-->" in srt.text

    feed = client.get("/api/activity").json()
    assert any(item["agent"] == "editor" for item in feed)

    edited = client.patch(f"/api/clips/{clip['id']}", json={"title": "A better title"}).json()
    assert edited["title"] == "A better title"
    assert client.post(f"/api/clips/{clip['id']}/post").status_code == 409  # not approved yet
    assert client.post(f"/api/clips/{clip['id']}/approve").json()["status"] == "approved"
    assert client.post(f"/api/clips/{clip['id']}/post").json()["queued"]
    client.app.state.runner.wait_idle(timeout=60)
    clip = client.get("/api/state").json()["jobs"][0]["clips"][0]
    assert clip["upload"]["status"] == "dry_run"


def test_reject_and_missing(client):
    assert client.post("/api/clips/999/approve").status_code == 404
    assert client.get("/media/clips/999/video").status_code == 404


def test_analytics_panel(client, settings):
    from tests.test_analyst import FakeAnalytics, upload
    empty = client.get("/api/analytics").json()
    assert empty["rows"] == [] and empty["posted"] == 0 and empty["notes"] == ""
    # not signed in: the pull explains what to do instead of crashing
    conn = db.connect(settings.db_path)
    try:
        upload(conn, "vidA", "2026-12-01T12:00:00+00:00", title="Dead duck")
        from datetime import date
        from shorts.stages.analyst import run_analyst
        run_analyst(settings, conn, client=FakeAnalytics(), today=date(2026, 12, 18))
    finally:
        conn.close()
    view = client.get("/api/analytics").json()
    assert view["rows"][0]["title"] == "Dead duck" and view["rows"][0]["views"] == 4000
    assert view["rows"][0]["url"] == "https://youtube.com/shorts/vidA" and view["last_pull"] == "2026-12-18"
    r = client.post("/api/analytics/pull")
    assert r.status_code == 409 and "shorts auth youtube" in r.json()["detail"]
