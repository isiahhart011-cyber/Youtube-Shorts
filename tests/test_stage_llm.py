import json

import pytest
from pydantic import BaseModel

from shorts.core import db
from shorts.core.errors import StageError
from shorts.core.llm import LLMClient, extract_json, render_prompt
from shorts.core.stage import Stage, atomic_path, execute, write_json_atomic


class Counter(Stage):
    name = "counter"

    def __init__(self, fail_times=0):
        self.runs = 0
        self.fail_times = fail_times

    def run(self, job, ctx):
        self.runs += 1
        if self.runs <= self.fail_times:
            raise self.fail(job, "boom", "try again")


def make_job(conn):
    job_id = db.add_source_and_job(conn, "k1", "inbox", "local", "/tmp/x.mp4", "own")
    return db.get_job(conn, job_id)


def test_stage_skips_when_done_and_force_reruns(ctx, conn):
    job = make_job(conn)
    stage = Counter()
    assert execute(stage, job, ctx) == "done"
    assert execute(stage, job, ctx) == "skipped"
    assert stage.runs == 1
    ctx.force = True
    assert execute(stage, job, ctx) == "done"
    assert stage.runs == 2


def test_failed_stage_is_recorded_and_retried(ctx, conn):
    job = make_job(conn)
    stage = Counter(fail_times=1)
    with pytest.raises(StageError):
        execute(stage, job, ctx)
    assert db.last_stage_status(conn, job.id, "counter") == "failed"
    assert db.last_error(conn, job.id) == ("counter", "boom", "try again")
    assert execute(stage, job, ctx) == "done"


def test_job_without_rights_refused(ctx, conn):
    job = make_job(conn)
    job.rights = ""
    with pytest.raises(StageError, match="rights"):
        execute(Counter(), job, ctx)


def test_atomic_write(tmp_path):
    target = tmp_path / "out.json"
    write_json_atomic(target, {"a": 1})
    assert json.loads(target.read_text()) == {"a": 1}
    with pytest.raises(RuntimeError):
        with atomic_path(target) as tmp:
            tmp.write_text("half")
            raise RuntimeError("crash")
    assert json.loads(target.read_text()) == {"a": 1}
    assert not list(tmp_path.glob("*.tmp*"))


@pytest.mark.parametrize("text,expected", [
    ('{"a": 1}', {"a": 1}),
    ('Here you go:\n```json\n[{"a": 1}]\n```', [{"a": 1}]),
    ('Sure! {"title": "x", "n": [1,2]} hope that helps', {"title": "x", "n": [1, 2]}),
    ('noise [1, 2, 3] more', [1, 2, 3]),
])
def test_extract_json(text, expected):
    assert extract_json(text) == expected


def test_extract_json_none():
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_render_prompt():
    assert render_prompt("a {{x}} b {{ y }}", {"x": "1", "y": 7}) == "a 1 b 7"
    with pytest.raises(KeyError):
        render_prompt("{{missing}}", {})


class Reply(BaseModel):
    title: str


def test_call_json_validates_retries_and_caches(settings, conn):
    prompt_dir = settings.prompts_dir
    (prompt_dir / "unit.md").write_text("Give a title for {{topic}}")
    replies = iter(['{"wrong": 1}', '```json\n{"title": "Fixed"}\n```'])
    sent = []

    def fake_send(system, user):
        sent.append(user)
        return next(replies), 10, 5

    llm = LLMClient(settings, conn, send=fake_send)
    out = llm.call_json("unit", {"topic": "habits"}, Reply, job_id=None)
    assert out.title == "Fixed"
    assert len(sent) == 2 and "previous reply was invalid" in sent[1]
    # second call hits the cache: no new sends
    again = llm.call_json("unit", {"topic": "habits"}, Reply, job_id=None)
    assert again.title == "Fixed" and len(sent) == 2
    usage = conn.execute("SELECT COUNT(*), SUM(cached) FROM llm_usage").fetchone()
    assert tuple(usage) == (3, 1)


def test_call_json_without_key_fails_clearly(settings, conn):
    (settings.prompts_dir / "unit.md").write_text("x {{a}}")
    with pytest.raises(StageError, match="ANTHROPIC_API_KEY"):
        LLMClient(settings, conn).call_json("unit", {"a": "b"}, Reply)


def test_claude_code_provider_writes_question_then_reads_answer(settings, conn):
    from shorts.core.errors import ClaudeAnswerNeeded
    settings.llm.provider = "claude_code"
    (settings.prompts_dir / "unit.md").write_text("Give a title for {{topic}}")
    llm = LLMClient(settings, conn)
    with pytest.raises(ClaudeAnswerNeeded) as info:
        llm.call_json("unit", {"topic": "habits"}, Reply, job_id=7)
    questions = list((settings.job_dir(7) / "claude_inbox").glob("unit-*.md"))
    assert len(questions) == 1 and "habits" in questions[0].read_text()
    answer = settings.job_dir(7) / "llm_cache" / (questions[0].stem + ".json")
    assert str(answer) in info.value.hint
    answer.write_text('{"title": "From Claude"}')
    assert llm.call_json("unit", {"topic": "habits"}, Reply, job_id=7).title == "From Claude"
