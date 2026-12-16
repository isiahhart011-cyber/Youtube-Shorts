# Eddie the Editor: dashboard plan and build prompt

Eddie the Editor is the face of this pipeline: a web dashboard where you paste a YouTube link, watch each agent work, review the finished Shorts and post them. This file has the plan (Part A) and a prompt you can give Claude Code in this repo to extend or rebuild the dashboard (Part B).

The first version is already built and lives in `shorts/dashboard/`. Start it with:

```bash
uv sync
uv run shorts dashboard        # opens http://127.0.0.1:8000
```

---

## Part A. Plan

### A1. What it is for

| You want to | Eddie does |
|---|---|
| Start work without the terminal | A big "paste a YouTube link" box with a rights picker and a "stop after" picker (review, posting, or editing only) |
| See the agents work | One card per agent (Ingest, Clip Selector, Editor, Metadata Writer, Reviewer, Poster) that lights up while it works and shows its last log lines |
| Follow a video through the pipeline | A lane per video with a node per stage: done, running, failed |
| See everything as it happens | A live activity terminal fed by the pipeline's own logging |
| Review the Shorts | A gallery of 9:16 clips with title, hashtags, score, the selector's reason and the check results. Click a clip to open the big player: the Short with its burned-in captions, the caption lines in sync (click one to jump there), Copy and .srt download for the captions, and the post caption (title, description, hashtags) with Copy |
| Interact with the agents | Approve, reject (with a note), edit title or description, swap in an alternative title, post, redo any agent for a video, retry a failed video |

### A2. How it fits the existing code

The dashboard adds no second pipeline. It calls the same functions the `shorts` CLI calls, so anything that works in `shorts run` works in Eddie.

```text
browser (index.html)
   │  polls every 1.5 s, sends actions
   ▼
FastAPI app  shorts/dashboard/server.py
   │  reads SQLite (jobs, stage_runs, clips, uploads, quota_ledger)
   │  queues work
   ▼
Runner thread  shorts/dashboard/runner.py
   │  one job at a time (Whisper and FFmpeg are heavy; job.log stays per-job)
   │  calls shorts.pipeline.run_job(...) and core.stage.execute(...)
   ▼
the agents in shorts/stages/*  (unchanged)
```

- **New job from a link:** `POST /api/jobs` turns the URL into the same key Scout uses (`youtube:<id>`), so pasting the same video twice reuses the job. The job gets `source_type: url`, which Ingest already downloads with yt-dlp.
- **Active agent:** `run_job` takes an `on_stage` callback; the runner records the current stage.
- **Live feed:** a logging handler on the `shorts` logger keeps the last 500 INFO+ lines in memory, tagged with agent and job.
- **Review gate:** the buttons call `shorts.stages.reviewer.gate` (`approve`, `reject`, `edit`), the same as `shorts review`.
- **Posting:** "Post to YouTube" queues the Poster stage for that clip's job. `poster.dry_run: true` (the default) only logs the upload.
- **Media:** rendered clips and thumbnails are served from `data/` only.

### A3. API

| Method and path | What it does |
|---|---|
| `GET /` | The dashboard page |
| `GET /api/health` | Mode, channel, poster mode, whether the Claude key and YouTube sign-in exist, the agent list |
| `GET /api/state` | Every job with stage statuses, last error with hint, clips (with media URLs and last upload), worker status, today's quota |
| `GET /api/activity?after=N` | Feed lines after sequence N |
| `POST /api/jobs` `{url, rights, until}` | New job from a link, queued |
| `POST /api/jobs/{id}/run` `{stage?, force?, until?}` | Retry a job, or redo one agent |
| `GET /api/jobs/{id}/log` | Tail of `data/jobs/<id>/job.log` |
| `POST /api/clips/{id}/approve` | Approve |
| `POST /api/clips/{id}/reject` `{note}` | Reject |
| `PATCH /api/clips/{id}` `{title?, description?}` | Edit |
| `POST /api/clips/{id}/post` | Queue the Poster (409 unless approved) |
| `GET /api/clips/{id}/captions` | The caption lines on the video (from the Editor's word timings) and their full text |
| `GET /media/clips/{id}/captions.srt` | The same captions as an .srt file |
| `GET /media/clips/{id}/video`, `/thumb` | The render and thumbnail |

### A4. Look

Dark mission-control style from cairo's two references: deep navy ground, panels with thin borders, one neon colour per agent (cyan, orange, blue, green, pink, yellow), hexagon agent icons with play, check and hourglass status rings, pipeline lanes along the bottom like the timeline in reference 1, and a team-lead card in the middle like reference 2. Eddie himself is an orange robot with a clapperboard on his head and a camera-lens eye; he says what the team is doing in a speech bubble.

### A4b. How Eddie picks clips

The Clip Selector reads the whole transcript (in chunks of `clip_selector.chunk_minutes`), lists every self-contained moment with viral potential (hot takes, surprising facts, stories with a twist, conflict, humour, quotable lines), sets exact cut points, then scores each from 0 to 10 on hook (first 3 seconds), curiosity, emotion, payoff and shareability and combines them into one score. Once the Analyst stores views and retention, the best and worst performing past Shorts are fed into that scoring so picks follow what your audience actually clicks and watches. The viewer shows these signals as "Why it should get clicks".

### A5. Demo mode

The same `index.html` runs with no server. When `/api/health` doesn't answer, the page switches to a demo engine in the browser that walks a pasted link through every agent with sample log lines and sample clips (animated word-by-word captions on a placeholder frame). A yellow "Demo" pill and a note at the bottom say so. This is how the hosted demo on Claude works.

### A6. Safety

- Listens on 127.0.0.1 by default. There is no login, so `--host 0.0.0.0` prints a warning.
- Rights are required for every pasted link (`own`, `permission`, `cc-by`), the same rule as `config.yaml` sources.
- Uploads stay private or scheduled; dry run is on until you turn it off.
- Media is only served from inside `data/`.

### A7. Next steps (not built yet)

1. Server-sent events instead of polling.
2. Upload a local file from the browser (drag and drop into `data/inbox/`).
3. A settings panel for caption style, clip length and posting slots (writes `config.yaml`).
4. "Ask Eddie": a chat box that sends your note to the Clip Selector or Metadata Writer to redo one clip ("make the hook punchier").
5. Trim handles on each clip (change start and end, re-render just that clip).
6. Analyst panel with views and retention once the Analyst agent exists.

---

## Part B. Build prompt for Claude Code

Copy everything in the block into Claude Code, opened in this repo.

```text
You are working in the Youtube-Shorts repo. Read README.md, docs/BUILD_PROMPTS.md and
docs/DASHBOARD_BUILD_PROMPT.md first. The pipeline agents live in shorts/stages/ and must
stay usable from the `shorts` CLI. The dashboard, "Eddie the Editor", lives in
shorts/dashboard/ (server.py = FastAPI app, runner.py = background worker and activity
feed, static/index.html = the whole UI with a built-in demo mode).

Goal: <describe the change, e.g. "add A7 item 2: drag and drop a local video">

Rules:
- Reuse the pipeline: call shorts.pipeline.run_job / core.stage.execute and the
  reviewer gate functions. Never copy stage logic into the dashboard.
- All work goes through the Runner queue (one job at a time). Requests open their own
  SQLite connection with shorts.core.db.connect and close it.
- Every pasted or uploaded source needs a rights value (own | permission | cc-by).
- Keep index.html a single self-contained file: inline CSS and JS, no build step, Google
  Fonts only. Keep demo mode working: every new API call needs a matching method in
  makeDemo() so the page still runs with no server.
- Keep the look: dark navy, one neon colour per agent, Eddie in orange (#ff7a1a).
  Text from the server is untrusted: escape it with esc() before it goes into HTML.
- Serve files only from inside data/. Keep 127.0.0.1 as the default host.
- Add or update tests in tests/test_dashboard.py (FastAPI TestClient, FakeLLM, videos
  generated with FFmpeg; no network). Run `uv run pytest` and make it pass.
- Update the API table and the plan in docs/DASHBOARD_BUILD_PROMPT.md, and README
  section "Eddie the Editor".
- Commit with a clear message and push. Never force-push. Never commit .env, secrets/
  or data/.
```
