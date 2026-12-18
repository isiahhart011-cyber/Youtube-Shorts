"""The `shorts` command line."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from shorts.core import db
from shorts.core.config import Settings, load_config
from shorts.core.errors import ShortsError
from shorts.core.logging import job_log, setup_logging

app = typer.Typer(help="Turn long-form videos into YouTube Shorts and upload them.", no_args_is_help=True)
auth_app = typer.Typer(help="Sign in to services.")
app.add_typer(auth_app, name="auth")
console = Console()
STATE: dict = {"config": None, "verbose": False}


@app.callback()
def main(config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.yaml"),
         verbose: bool = typer.Option(False, "--verbose", "-v", help="Show debug output, including every FFmpeg command")) -> None:
    STATE["config"] = config
    STATE["verbose"] = verbose
    setup_logging(verbose)


def settings() -> Settings:
    return load_config(STATE["config"])


def fail(exc: ShortsError) -> None:
    console.print(f"[bold red]Error:[/] {exc.message}")
    if exc.hint:
        console.print(f"[yellow]Hint:[/] {exc.hint}")
    raise typer.Exit(1)


@app.command()
def init() -> None:
    """Create data folders and the database, and copy .env.example to .env if missing."""
    try:
        s = settings()
    except ShortsError as exc:
        fail(exc)
    for sub in ("inbox", "jobs"):
        (s.data_dir / sub).mkdir(parents=True, exist_ok=True)
    s.secrets_dir.mkdir(parents=True, exist_ok=True)
    db.connect(s.db_path).close()
    env, example = s.root / ".env", s.root / ".env.example"
    if not env.exists() and example.exists():
        shutil.copy(example, env)
        console.print("Created .env from .env.example; add your ANTHROPIC_API_KEY to it.")
    console.print(f"[green]Ready.[/] Database at {s.db_path}. Drop videos into {s.data_dir / 'inbox'}.")


@app.command()
def doctor() -> None:
    """Check Python, FFmpeg, config, API key and OAuth files, and say what is missing."""
    from shorts.core import ffmpeg
    ok_all = True

    def line(ok: bool, name: str, detail: str) -> None:
        nonlocal ok_all
        ok_all = ok_all and ok
        console.print(f"{'[green]OK  [/]' if ok else '[red]MISS[/]'} {name}: {detail}")

    line(sys.version_info >= (3, 11), "Python", platform.python_version())
    ok, msg = ffmpeg.check_installed()
    line(ok, "FFmpeg", msg if ok else f"{msg}. Install it: see README step 2")
    line(shutil.which("yt-dlp") is not None, "yt-dlp", "found" if shutil.which("yt-dlp") else "not on PATH (run through `uv run`)")
    try:
        s = settings()
        line(True, "Config", str(s.config_path))
    except ShortsError as exc:
        line(False, "Config", exc.message)
        raise typer.Exit(1)
    missing_rights = [src.name for src in s.sources if not src.rights]
    line(not missing_rights, "Source rights", "every source has rights" if not missing_rights else f"missing on: {', '.join(missing_rights)}")
    if s.llm.provider == "claude_code":
        line(True, "LLM", "Claude Code answers questions in data/jobs/<id>/claude_inbox (no API key needed)")
    else:
        line(bool(s.anthropic_api_key), "ANTHROPIC_API_KEY",
             "set" if s.anthropic_api_key else "not set in .env (needed unless clip_selector.mode is local or llm.provider is claude_code)")
    line((s.secrets_dir / "client_secret.json").exists(), "YouTube OAuth client", "secrets/client_secret.json (README step 4)")
    token = s.secrets_dir / "token.json"
    line(token.exists(), "YouTube sign-in", "secrets/token.json (run `shorts auth youtube`)")
    if token.exists():
        from shorts.stages.poster import ANALYTICS_SCOPE
        has = ANALYTICS_SCOPE in token.read_text(encoding="utf-8")
        line(has, "YouTube Analytics access", "allowed (the Analyst can read views)" if has
             else "not allowed yet: run `shorts auth youtube` again so the Analyst can read views")
    fonts = list((s.root / "assets" / "fonts").glob("*.[ot]tf"))
    line(bool(fonts), "Caption font", fonts[0].name if fonts else f"no font in assets/fonts; system fallback replaces {s.editor.captions.font}")
    console.print("     Poster mode: " + ("dry run (nothing is uploaded)" if s.poster.dry_run else f"live, privacy {s.poster.privacy}"))
    if not ok_all:
        console.print("\n[yellow]Some items are missing; the pipeline runs as far as it can without them.[/]")


@app.command()
def run(job: Optional[int] = typer.Option(None, "--job", help="Run only this job"),
        until: Optional[str] = typer.Option(None, "--until", help="Stop after this stage, e.g. reviewer"),
        force: bool = typer.Option(False, "--force", help="Redo stages already done")) -> None:
    """Run Scout, then each pending job through every stage."""
    from shorts.pipeline import run_pipeline
    try:
        results = run_pipeline(settings(), job_id=job, until=until, force=force)
    except ShortsError as exc:
        fail(exc)
    except ValueError as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(2)
    if not results:
        console.print("No jobs to run. Put a video in data/inbox/ and run again.")
    failed = [j for j, ok in results.items() if not ok]
    if failed:
        console.print(f"[red]Jobs failed:[/] {', '.join(map(str, failed))}. See `shorts jobs` for the error and hint.")
        raise typer.Exit(1)


@app.command()
def stage(name: str = typer.Argument(..., help="scout, ingest, clip_selector, editor, metadata, reviewer, poster, analyst"),
          job: Optional[int] = typer.Option(None, "--job"),
          force: bool = typer.Option(False, "--force")) -> None:
    """Run one stage on its own."""
    from shorts.core.stage import StageContext, execute
    from shorts.pipeline import make_stage
    try:
        s = settings()
        conn = db.connect(s.db_path)
        if name == "scout":
            from shorts.stages.scout import run_scout
            new = run_scout(s, conn)
            console.print(f"Scout created {len(new)} job(s): {', '.join(map(str, new)) or 'none'}")
            return
        if job is None:
            console.print("[red]--job is required for this stage.[/] See `shorts jobs`.")
            raise typer.Exit(2)
        j = db.get_job(conn, job)
        if j is None:
            console.print(f"[red]No job {job}.[/]")
            raise typer.Exit(2)
        with job_log(s.job_dir(j.id)):
            result = execute(make_stage(name), j, StageContext(settings=s, conn=conn, force=force))
        console.print(f"{name}: {result}")
    except ShortsError as exc:
        fail(exc)
    except ValueError as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(2)


@app.command()
def jobs() -> None:
    """Table of jobs and stage status."""
    from shorts.pipeline import STAGE_ORDER
    s = settings()
    conn = db.connect(s.db_path)
    table = Table(title="Jobs")
    for col in ("id", "status", "source", *STAGE_ORDER, "clips", "last error"):
        table.add_column(col)
    for j in db.list_jobs(conn):
        st = db.stage_statuses(conn, j.id)
        clips = db.list_clips(conn, j.id)
        err = db.last_error(conn, j.id) if j.status == "failed" else None
        table.add_row(str(j.id), j.status, Path(j.location).name if j.source_type == "local" else j.location,
                      *[st.get(n, "-") for n in STAGE_ORDER], str(len(clips)),
                      f"{err[0]}: {err[1][:80]} ({err[2]})" if err else "")
    console.print(table)


def open_in_player(path: str) -> None:
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        console.print(f"[yellow]Could not open the video: {exc}[/]")


@app.command()
def review() -> None:
    """Approve, reject or edit clips waiting for review."""
    import json
    from shorts.stages.reviewer import gate
    s = settings()
    conn = db.connect(s.db_path)
    pending = db.list_clips(conn, statuses=["pending_review"])
    if not pending:
        console.print("Nothing waiting for review.")
        return
    for clip in pending:
        table = Table(title=f"Clip {clip.id} (job {clip.job_id})", show_header=False)
        table.add_row("Title", clip.title or "")
        table.add_row("Duration", f"{clip.duration:.1f}s  ({clip.start_s:.1f}-{clip.end_s:.1f}s in source)")
        table.add_row("Score", f"{clip.score:.2f} ({clip.selected_by})")
        table.add_row("Why", clip.reason)
        table.add_row("Hashtags", " ".join(clip.hashtag_list))
        table.add_row("Description", clip.description or "")
        warnings = [f"{k}: {v['detail']}" for k, v in clip.check_results.items() if k == "llm" or not v.get("ok", True)]
        table.add_row("Checks", "\n".join(warnings) or "all passed")
        row = conn.execute("SELECT title_alternatives FROM clips WHERE id=?", (clip.id,)).fetchone()
        alts = json.loads(row["title_alternatives"] or "[]")
        for i, alt in enumerate(alts, start=1):
            table.add_row(f"Alt title {i}", alt)
        table.add_row("File", clip.render_path or "")
        console.print(table)
        if s.review.open_player and clip.render_path:
            open_in_player(clip.render_path)
        while True:
            choice = typer.prompt("[a]pprove  [r]eject  [t]itle  [d]escription  [1/2] use alt title  [s]kip  [q]uit", default="s").strip().lower()
            if choice == "a":
                gate.approve(conn, clip.id)
                console.print("[green]Approved.[/]")
                break
            if choice == "r":
                gate.reject(conn, clip.id, typer.prompt("Reason"))
                console.print("Rejected.")
                break
            if choice == "t":
                gate.edit(conn, clip.id, title=typer.prompt("New title", default=clip.title or ""))
            elif choice == "d":
                gate.edit(conn, clip.id, description=typer.prompt("New description", default=clip.description or ""))
            elif choice in ("1", "2"):
                new = gate.use_alternative(conn, clip.id, int(choice) - 1)
                console.print(f"Title is now: {new}" if new else "No such alternative.")
            elif choice == "s":
                break
            elif choice == "q":
                return


@app.command()
def quota() -> None:
    """Show today's YouTube API use (days reset at midnight Pacific)."""
    from shorts.stages.poster import pacific_date
    s = settings()
    conn = db.connect(s.db_path)
    today = pacific_date()
    used = db.quota_used(conn, today)
    q = s.poster.quota
    table = Table(title=f"YouTube quota for {today} (Pacific)")
    for col in ("bucket", "used", "limit"):
        table.add_column(col)
    table.add_row("uploads (videos.insert calls)", str(used["upload_calls"]), f"{s.poster.daily_upload_limit} (your limit) / {q.upload_bucket_per_day} (Google)")
    table.add_row("default units", str(used["default"]), str(q.default_units_per_day))
    console.print(table)


@app.command()
def analyze(learn: bool = typer.Option(False, "--learn", help="Rewrite the learned notes now, even before 20 new Shorts")) -> None:
    """Analyst: pull views and retention for your Shorts and learn what works (run daily)."""
    from shorts.stages.analyst import run_analyst
    try:
        s = settings()
        summary = run_analyst(s, db.connect(s.db_path), learn_now=learn)
    except ShortsError as exc:
        fail(exc)
    console.print(f"Measured {summary['measured']} Short(s) today; {summary['tracked']} tracked in total."
                  + (" [green]Learned notes updated.[/]" if summary["learned"] else ""))
    console.print("See the numbers with `shorts report`.")


@app.command()
def report(limit: int = typer.Option(20, "--limit", help="How many Shorts to show")) -> None:
    """Table of your recent Shorts with views, retention and performance score."""
    from shorts.stages.analyst import report as analyst_report
    s = settings()
    conn = db.connect(s.db_path)
    rows = analyst_report(conn)
    if not rows:
        console.print("No numbers yet. Once a Short has been up for 2 days, run `shorts analyze`.")
        return
    rows = sorted(rows, key=lambda r: r["snapshot_date"] + (r["uploaded_at"] or ""), reverse=True)[:limit]
    table = Table(title="Your Shorts (latest numbers)")
    for col in ("clip", "title", "length", "views", "vs median", "avg watched", "likes", "comments", "subs", "performance", "as of"):
        table.add_column(col)
    for r in rows:
        table.add_row(str(r["clip_id"]), (r["title"] or "")[:48], f"{r['duration_s']:.0f}s", str(r["views"] or 0),
                      f"{r['vs_median']:.1f}x" if r["vs_median"] is not None else "-",
                      f"{r['avg_view_pct']:.0f}%" if r["avg_view_pct"] is not None else "-",
                      str(r["likes"] or 0), str(r["comments"] or 0), str(r["subs_gained"] or 0),
                      f"{r['performance']:.2f}", r["snapshot_date"])
    console.print(table)
    notes = s.prompts_dir / "learned_notes.md"
    if notes.exists():
        console.print(f"\n[bold]What Eddie has learned[/] ({notes}):\n{notes.read_text(encoding='utf-8')}")


@app.command()
def dashboard(host: str = typer.Option("127.0.0.1", "--host", help="Address to listen on"),
              port: int = typer.Option(8000, "--port", help="Port to listen on"),
              open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the dashboard in your browser")) -> None:
    """Start Eddie the Editor, the web dashboard: paste a link, watch the agents, review and post."""
    import threading
    import webbrowser
    import uvicorn
    from shorts.dashboard.server import create_app
    try:
        s = settings()
    except ShortsError as exc:
        fail(exc)
    for sub in ("inbox", "jobs"):
        (s.data_dir / sub).mkdir(parents=True, exist_ok=True)
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"
    console.print(f"[bold]Eddie the Editor[/] is on [cyan]{url}[/]  (Ctrl+C to stop)")
    if host not in ("127.0.0.1", "localhost"):
        console.print("[yellow]The dashboard has no login. Only listen beyond this computer on a network you trust.[/]")
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(s), host=host, port=port, log_level="warning")


@app.command("export-replay")
def export_replay_cmd(job: int = typer.Option(..., "--job", help="Job to export"),
                      out: Path = typer.Option(Path("data/replay"), "--out", help="Folder for index.html + replay/"),
                      title: str = typer.Option(None, "--title", help="Source title to show")) -> None:
    """Export a finished job as a static Eddie page that replays the real run (feed, pipeline, clips)."""
    from shorts.dashboard.replay import export_replay
    try:
        s = settings()
    except ShortsError as exc:
        fail(exc)
    index = export_replay(s, job, out, title)
    console.print(f"Replay written to [cyan]{index}[/]; publish the folder (index.html + replay/) as one page.")


@auth_app.command("youtube")
def auth_youtube() -> None:
    """Sign in to YouTube in your browser and save secrets/token.json."""
    from shorts.stages.poster import authorize
    try:
        authorize(settings(), interactive=True)
    except ShortsError as exc:
        fail(exc)
    console.print("[green]Signed in.[/] Token saved to secrets/token.json.")


if __name__ == "__main__":
    app()
