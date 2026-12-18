"""SQLite job state (stdlib sqlite3, WAL mode, numbered migrations)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from shorts.core.models import Clip, Job, from_row

MIGRATIONS: list[str] = [
    # 1: initial schema (BUILD_PROMPTS.md Part D3)
    """
    CREATE TABLE sources_seen (
        key TEXT PRIMARY KEY,
        source_name TEXT NOT NULL,
        location TEXT NOT NULL,
        rights TEXT NOT NULL,
        first_seen_at TEXT NOT NULL
    );
    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_key TEXT NOT NULL UNIQUE,
        source_type TEXT NOT NULL,
        location TEXT NOT NULL,
        rights TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE stage_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL REFERENCES jobs(id),
        clip_id INTEGER,
        stage TEXT NOT NULL,
        status TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        error TEXT,
        hint TEXT
    );
    CREATE INDEX stage_runs_job ON stage_runs(job_id, stage);
    CREATE TABLE clips (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL REFERENCES jobs(id),
        start_s REAL NOT NULL,
        end_s REAL NOT NULL,
        score REAL NOT NULL DEFAULT 0,
        reason TEXT NOT NULL DEFAULT '',
        hook_line TEXT NOT NULL DEFAULT '',
        selected_by TEXT NOT NULL DEFAULT 'llm',
        render_path TEXT,
        thumb_path TEXT,
        title TEXT,
        description TEXT,
        hashtags TEXT,
        title_alternatives TEXT,
        checks TEXT,
        status TEXT NOT NULL DEFAULT 'selected',
        review_note TEXT,
        reviewed_at TEXT
    );
    CREATE TABLE uploads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        clip_id INTEGER NOT NULL REFERENCES clips(id),
        video_id TEXT,
        url TEXT,
        privacy TEXT NOT NULL,
        publish_at TEXT,
        status TEXT NOT NULL,
        uploaded_at TEXT,
        error TEXT
    );
    CREATE TABLE quota_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        pacific_date TEXT NOT NULL,
        bucket TEXT NOT NULL,
        method TEXT NOT NULL,
        units INTEGER NOT NULL,
        at TEXT NOT NULL
    );
    CREATE TABLE llm_usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER,
        prompt TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        cached INTEGER NOT NULL DEFAULT 0,
        at TEXT NOT NULL
    );
    CREATE TABLE analytics (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        video_id TEXT NOT NULL,
        snapshot_date TEXT NOT NULL,
        views INTEGER,
        avg_view_duration_s REAL,
        avg_view_pct REAL,
        likes INTEGER,
        comments INTEGER,
        subs_gained INTEGER
    );
    """,
    # 2: Analyst (Agent 8): one snapshot per video per day, and a small key/value store for its bookkeeping
    """
    DELETE FROM analytics WHERE id NOT IN (SELECT MAX(id) FROM analytics GROUP BY video_id, snapshot_date);
    CREATE UNIQUE INDEX analytics_video_day ON analytics(video_id, snapshot_date);
    CREATE TABLE analyst_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
]


def now() -> str:
    """UTC timestamp in ISO 8601."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    """Open the database, creating and migrating it if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
    return int(row["v"] or 0)


def migrate(conn: sqlite3.Connection) -> None:
    """Apply any migrations newer than the stored schema version."""
    current = schema_version(conn)
    for number, sql in enumerate(MIGRATIONS, start=1):
        if number <= current:
            continue
        with conn:
            conn.executescript(sql)
            conn.execute("INSERT INTO schema_version(version) VALUES (?)", (number,))


# --- sources and jobs -------------------------------------------------------

def source_seen(conn: sqlite3.Connection, key: str) -> bool:
    return conn.execute("SELECT 1 FROM sources_seen WHERE key=?", (key,)).fetchone() is not None


def add_source_and_job(conn: sqlite3.Connection, key: str, source_name: str, source_type: str,
                       location: str, rights: str) -> int:
    """Record a new source and create its pending job. Returns the job id."""
    ts = now()
    with conn:
        conn.execute("INSERT INTO sources_seen(key, source_name, location, rights, first_seen_at) VALUES (?,?,?,?,?)",
                     (key, source_name, location, rights, ts))
        cur = conn.execute(
            "INSERT INTO jobs(source_key, source_type, location, rights, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (key, source_type, location, rights, "pending", ts, ts))
    return int(cur.lastrowid)


def get_job(conn: sqlite3.Connection, job_id: int) -> Job | None:
    return from_row(Job, conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def list_jobs(conn: sqlite3.Connection, statuses: Iterable[str] | None = None) -> list[Job]:
    if statuses:
        st = list(statuses)
        rows = conn.execute(f"SELECT * FROM jobs WHERE status IN ({','.join('?' * len(st))}) ORDER BY id", st).fetchall()
    else:
        rows = conn.execute("SELECT * FROM jobs ORDER BY id").fetchall()
    return [from_row(Job, r) for r in rows]  # type: ignore[misc]


def set_job_status(conn: sqlite3.Connection, job_id: int, status: str, error: str | None = None) -> None:
    with conn:
        conn.execute("UPDATE jobs SET status=?, error=?, updated_at=? WHERE id=?", (status, error, now(), job_id))


# --- stage runs -------------------------------------------------------------

def start_stage_run(conn: sqlite3.Connection, job_id: int, stage: str, clip_id: int | None = None) -> int:
    with conn:
        cur = conn.execute("INSERT INTO stage_runs(job_id, clip_id, stage, status, started_at) VALUES (?,?,?,?,?)",
                           (job_id, clip_id, stage, "running", now()))
    return int(cur.lastrowid)


def finish_stage_run(conn: sqlite3.Connection, run_id: int, status: str, error: str | None = None, hint: str | None = None) -> None:
    with conn:
        conn.execute("UPDATE stage_runs SET status=?, finished_at=?, error=?, hint=? WHERE id=?",
                     (status, now(), error, hint, run_id))


def last_stage_status(conn: sqlite3.Connection, job_id: int, stage: str) -> str | None:
    """Status of the most recent non-skipped run of a stage for a job."""
    row = conn.execute(
        "SELECT status FROM stage_runs WHERE job_id=? AND stage=? AND status!='skipped' ORDER BY id DESC LIMIT 1",
        (job_id, stage)).fetchone()
    return row["status"] if row else None


def stage_statuses(conn: sqlite3.Connection, job_id: int) -> dict[str, str]:
    out: dict[str, str] = {}
    for row in conn.execute("SELECT stage, status FROM stage_runs WHERE job_id=? AND status!='skipped' ORDER BY id", (job_id,)):
        out[row["stage"]] = row["status"]
    return out


def last_error(conn: sqlite3.Connection, job_id: int) -> tuple[str, str, str] | None:
    row = conn.execute("SELECT stage, error, hint FROM stage_runs WHERE job_id=? AND status='failed' ORDER BY id DESC LIMIT 1",
                       (job_id,)).fetchone()
    return (row["stage"], row["error"] or "", row["hint"] or "") if row else None


# --- clips ------------------------------------------------------------------

def add_clip(conn: sqlite3.Connection, job_id: int, start_s: float, end_s: float, score: float, reason: str,
             hook_line: str, selected_by: str) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO clips(job_id, start_s, end_s, score, reason, hook_line, selected_by, status) VALUES (?,?,?,?,?,?,?,?)",
            (job_id, start_s, end_s, score, reason, hook_line, selected_by, "selected"))
    return int(cur.lastrowid)


def delete_clips(conn: sqlite3.Connection, job_id: int) -> None:
    """Remove a job's clips that were never uploaded (used when the selector is forced)."""
    with conn:
        conn.execute("DELETE FROM clips WHERE job_id=? AND status!='uploaded' AND id NOT IN (SELECT clip_id FROM uploads)", (job_id,))


def get_clip(conn: sqlite3.Connection, clip_id: int) -> Clip | None:
    return from_row(Clip, conn.execute("SELECT * FROM clips WHERE id=?", (clip_id,)).fetchone())


def list_clips(conn: sqlite3.Connection, job_id: int | None = None, statuses: Iterable[str] | None = None) -> list[Clip]:
    sql, args = "SELECT * FROM clips WHERE 1=1", []
    if job_id is not None:
        sql += " AND job_id=?"
        args.append(job_id)
    if statuses:
        st = list(statuses)
        sql += f" AND status IN ({','.join('?' * len(st))})"
        args.extend(st)
    return [from_row(Clip, r) for r in conn.execute(sql + " ORDER BY id", args).fetchall()]  # type: ignore[misc]


def update_clip(conn: sqlite3.Connection, clip_id: int, **values: Any) -> None:
    if not values:
        return
    cols = ", ".join(f"{k}=?" for k in values)
    with conn:
        conn.execute(f"UPDATE clips SET {cols} WHERE id=?", (*values.values(), clip_id))


# --- uploads, quota, llm usage ---------------------------------------------

def add_upload(conn: sqlite3.Connection, clip_id: int, video_id: str | None, url: str | None, privacy: str,
               publish_at: str | None, status: str, error: str | None = None) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO uploads(clip_id, video_id, url, privacy, publish_at, status, uploaded_at, error) VALUES (?,?,?,?,?,?,?,?)",
            (clip_id, video_id, url, privacy, publish_at, status, now(), error))
    return int(cur.lastrowid)


def taken_publish_slots(conn: sqlite3.Connection) -> set[str]:
    return {r["publish_at"] for r in conn.execute("SELECT publish_at FROM uploads WHERE publish_at IS NOT NULL AND status='uploaded'")}


def record_quota(conn: sqlite3.Connection, pacific_date: str, bucket: str, method: str, units: int) -> None:
    with conn:
        conn.execute("INSERT INTO quota_ledger(pacific_date, bucket, method, units, at) VALUES (?,?,?,?,?)",
                     (pacific_date, bucket, method, units, now()))


def quota_used(conn: sqlite3.Connection, pacific_date: str) -> dict[str, int]:
    """Units used per bucket on a Pacific date, plus the count of uploads."""
    used = {"uploads": 0, "default": 0, "upload_calls": 0}
    for row in conn.execute("SELECT bucket, SUM(units) AS u, COUNT(*) AS n FROM quota_ledger WHERE pacific_date=? GROUP BY bucket",
                            (pacific_date,)):
        used[row["bucket"]] = int(row["u"] or 0)
        if row["bucket"] == "uploads":
            used["upload_calls"] = int(row["n"])
    return used


def record_llm_usage(conn: sqlite3.Connection, job_id: int | None, prompt: str, model: str,
                     input_tokens: int, output_tokens: int, cached: bool) -> None:
    with conn:
        conn.execute("INSERT INTO llm_usage(job_id, prompt, model, input_tokens, output_tokens, cached, at) VALUES (?,?,?,?,?,?,?)",
                     (job_id, prompt, model, input_tokens, output_tokens, int(cached), now()))


# --- analytics (Analyst) ---------------------------------------------------

def save_snapshot(conn: sqlite3.Connection, video_id: str, snapshot_date: str, metrics: dict[str, Any]) -> None:
    """Store (or replace) one day's numbers for a video."""
    with conn:
        conn.execute(
            """INSERT INTO analytics(video_id, snapshot_date, views, avg_view_duration_s, avg_view_pct, likes, comments, subs_gained)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(video_id, snapshot_date) DO UPDATE SET views=excluded.views,
                 avg_view_duration_s=excluded.avg_view_duration_s, avg_view_pct=excluded.avg_view_pct,
                 likes=excluded.likes, comments=excluded.comments, subs_gained=excluded.subs_gained""",
            (video_id, snapshot_date, metrics.get("views"), metrics.get("avg_view_duration_s"), metrics.get("avg_view_pct"),
             metrics.get("likes"), metrics.get("comments"), metrics.get("subs_gained")))


def latest_snapshots(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The newest snapshot of every uploaded Short, joined with its clip (title, hook, reason, score, length)."""
    return conn.execute(
        """SELECT a.*, u.clip_id, u.url, u.uploaded_at, u.publish_at, c.job_id, c.title, c.hook_line, c.reason,
                  c.score AS clip_score, c.start_s, c.end_s, c.end_s - c.start_s AS duration_s
           FROM analytics a
           JOIN uploads u ON u.video_id = a.video_id AND u.status = 'uploaded'
           JOIN clips c ON c.id = u.clip_id
           WHERE a.id IN (SELECT MAX(id) FROM analytics GROUP BY video_id)
           GROUP BY a.video_id
           ORDER BY a.snapshot_date DESC, a.id DESC""").fetchall()


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM analyst_meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute("INSERT INTO analyst_meta(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, value))
