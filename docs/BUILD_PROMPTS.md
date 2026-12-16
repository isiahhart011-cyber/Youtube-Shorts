# YouTube Shorts Pipeline: Claude Code Build Prompts

Version 1 · 2026-12-16

This file holds everything Claude Code needs to build the pipeline in your GitHub repo:

- **Part A:** the recommended agents and why.
- **Part B:** the master build prompt. Paste it in the first Claude Code session.
- **Part C:** one detailed prompt per agent. Paste one per session, in order.
- **Part D:** shared reference (config, database, README). Both B and C point at it, so keep this whole file in the repo.

## How to use this file

Repository: **https://github.com/isiahhart011-cyber/Youtube-Shorts**

1. Clone the repo and copy this file into it as `docs/BUILD_PROMPTS.md`:
   ```bash
   git clone https://github.com/isiahhart011-cyber/Youtube-Shorts.git
   cd Youtube-Shorts
   mkdir -p docs && cp ~/Downloads/shorts-pipeline-build-prompts.md docs/BUILD_PROMPTS.md
   ```
2. Give Claude Code full editing rights in this folder. Start it with `claude --permission-mode acceptEdits` so file edits don't need approval one by one. Part B also has it write `.claude/settings.json`, which pre-approves the git, uv, pytest, FFmpeg and yt-dlp commands it needs and blocks it from reading `.env` and `secrets/`. Restart Claude Code once that file exists. If you'd rather approve nothing at all, `claude --dangerously-skip-permissions` also works, but it removes every safety prompt.
3. Paste **Part B**. Claude Code builds the scaffold and shared core, commits and pushes, then stops.
4. Review it and run the tests. Then start a new session and paste the **Agent 1** prompt from Part C. Repeat for each agent in order.
5. Build one agent per session. Each prompt ends with a "Done when" list. Don't move on until that list passes on your machine.

Assumptions (change them in `config/config.yaml`, not in code): long-form talking-head source videos, a speech-driven niche, 1 to 3 Shorts a day, YouTube only.

---

## Part A: Recommended agents

You need **7 agents plus an orchestrator**, with an 8th (Analyst) later. Only four of them call an LLM. The rest are plain, predictable code, which makes them cheaper and easier to debug.

| # | Agent | Job | Uses an LLM? | Build in milestone 1? |
|---|---|---|---|---|
| 0 | Orchestrator | Runs agents in order, tracks job state, resumes and retries | No | Yes (Part B) |
| 1 | Scout | Finds new source videos from the sources you allow and queues them | No (optional later) | Yes, local folder + URL list |
| 2 | Ingest | Downloads or copies, probes, extracts audio, transcribes with word timestamps | No | Yes |
| 3 | Clip Selector | Picks the best 15 to 60 s moments from the transcript | Yes | Yes |
| 4 | Editor | Cuts, reframes to 9:16, captions, cleans audio, renders 1080x1920 | No | Yes (hook text, music after) |
| 5 | Metadata Writer | Title, description, hashtags, thumbnail frame | Yes | Yes |
| 6 | Reviewer | Automatic quality checks + an LLM check, then the human approval gate | Yes (check only) | Yes, CLI gate |
| 7 | Poster | Uploads to YouTube as private or scheduled, tracks quota | No | Yes |
| 8 | Analyst | Pulls views and retention and feeds them back into clip scoring | Yes (optional) | No, later phase |

Why this split:

- **Discovery is its own agent** so "where content comes from" can change (folder today, channels or feeds later) without touching anything else.
- **Clip picking and editing are separate.** A bad pick can be re-picked without re-transcribing, and a caption style change can be re-rendered without new LLM calls.
- **Review has two layers.** Automated checks catch broken renders, wrong sizes, cut-off sentences and risky titles before a human spends time on them. The human gate (or auto-approve) makes the final call.
- **Fewer agents were considered.** Merging Ingest into Scout or Metadata into Clip Selector saves little and makes retries coarser. More agents (a separate captioner or audio agent) would add handoffs without adding judgment, so those live inside the Editor as modules.

```
Scout → Ingest → Clip Selector → Editor → Metadata Writer → Reviewer → Poster → (Analyst → Clip Selector scoring)
```

---

## Part B: Master build prompt

> Paste everything between the two lines into the first Claude Code session.

---

You are building a Python pipeline that turns long-form source videos into finished YouTube Shorts and uploads them. Read `docs/BUILD_PROMPTS.md` in full before writing code; Part A explains the agents and Part D holds the config, database and README specs you must follow.

**In this session, build only the scaffold, the shared core and the orchestrator. Do not build any agent's real logic yet.** Each agent gets its own later session.

### Repository and editing rights

- You are working in the user's repo **https://github.com/isiahhart011-cyber/Youtube-Shorts** (`origin`). You have full editorial access: create, edit, move and delete any file in the repo, install dependencies with `uv`, run commands, commit, and push to `main`.
- First, check `git remote -v` points at that URL and `git status` is clean. If the repo is empty, create the initial commit yourself.
- Create `.claude/settings.json` so future sessions run without constant prompts:
  ```json
  {
    "permissions": {
      "allow": [
        "Bash(git:*)", "Bash(uv:*)", "Bash(pytest:*)", "Bash(python:*)",
        "Bash(ffmpeg:*)", "Bash(ffprobe:*)", "Bash(yt-dlp:*)",
        "Bash(ls:*)", "Bash(mkdir:*)", "Bash(cat:*)"
      ],
      "deny": [
        "Read(./.env)", "Read(./.env.*)", "Read(./secrets/**)",
        "Bash(git push --force:*)", "Bash(git push -f:*)"
      ]
    }
  }
  ```
- Commit in small steps with clear messages (`core: add stage base class with resume`). Push to `main` at the end of each session, after the tests pass.
- Never force-push, rewrite history, or commit `.env`, `secrets/`, `data/` or model files. Before each commit, run `git status` and check that nothing in those paths is staged.

### Goals and constraints

- Python 3.11+, managed with `uv`. Package name `shorts`. CLI entry point `shorts` built with Typer.
- Each agent is a stage that can run on its own (`shorts stage <name> --job <id>`) or as part of `shorts run`. Every stage is **resumable**: it skips work that is already done and retries only what failed.
- Job state lives in SQLite at `data/shorts.db` using the standard library `sqlite3` module (no ORM). Schema in Part D.
- All settings live in `config/config.yaml`, loaded into typed pydantic models. A bad or missing value must fail at startup with a message that names the key and the file.
- Secrets live in `.env` (loaded with python-dotenv) and in `secrets/` (Google OAuth files). Both are git-ignored. Provide `.env.example` with names only. Never log a secret.
- FFmpeg and ffprobe are called with `subprocess.run([...], check=False)`, never `shell=True`. Every FFmpeg command is logged in full at DEBUG level so it can be rerun by hand.
- Logging: standard `logging` with `rich` console output, plus one log file per job at `data/jobs/<job_id>/job.log`.
- Errors: every stage raises `StageError(stage, job_id, message, hint)`. The CLI prints the message and the hint (for example "FFmpeg not found on PATH. Install it: see README step 2.") and exits non-zero. No bare `except:`.
- Network calls (LLM, YouTube) retry with `tenacity` using exponential backoff, at most 3 attempts, and never retry a 4xx error other than 429.
- Tests with `pytest`. Generate a 10-second test video with FFmpeg in a fixture (`testsrc` + `sine`), so no binary files go in the repo.
- Content rights: the pipeline only processes sources the user owns or has permission to use. Every source record carries a `rights` field; no stage may process a source without it.

### Repository layout to create

```text
.
├── pyproject.toml
├── README.md
├── .env.example
├── .gitignore                # .env, data/, secrets/, *.db, __pycache__/, .venv/
├── config/
│   ├── config.yaml
│   └── prompts/
│       └── default/          # topics.md, locate.md, score.md, metadata.md, review.md
├── shorts/
│   ├── __init__.py
│   ├── cli.py
│   ├── pipeline.py           # run_pipeline()
│   ├── core/
│   │   ├── config.py
│   │   ├── db.py
│   │   ├── models.py
│   │   ├── stage.py
│   │   ├── llm.py            # thin Claude client: prompt file + JSON schema → validated dict
│   │   ├── ffmpeg.py         # run(), probe(), helpers
│   │   ├── logging.py
│   │   └── errors.py
│   └── stages/
│       ├── scout.py
│       ├── ingest.py
│       ├── clip_selector/    # __init__.py, topics.py, locate.py, score.py, refine.py, fallback.py
│       ├── editor/           # __init__.py, cut.py, reframe.py, captions.py, audio.py, render.py
│       ├── metadata.py
│       ├── reviewer/         # __init__.py, checks.py, llm_check.py, gate.py
│       ├── poster.py
│       └── analyst.py
├── assets/
│   ├── fonts/                # README says which free font to download (e.g. Montserrat ExtraBold, OFL)
│   └── music/
├── data/                     # git-ignored: inbox/, jobs/<job_id>/, shorts.db
├── secrets/                  # git-ignored
└── tests/
```

### Shared core to build now

1. **`core/config.py`**: pydantic models matching the Part D config exactly. `load_config(path)` returns a `Settings` object. Environment variables override secrets only.
2. **`core/db.py`**: creates the Part D schema on first run, with a `schema_version` table and simple numbered migrations. Helper functions for each table. Use WAL mode.
3. **`core/models.py`**: dataclasses for `Source`, `Job`, `Clip`, `Upload`, `StageRun`.
4. **`core/stage.py`**: an abstract `Stage` with `name`, `run(job)`, and a wrapper that records start, finish, status and error in `stage_runs`, skips a stage already `done` unless `--force`, and writes outputs atomically (write to `*.tmp`, then rename).
5. **`core/llm.py`**: `call_json(prompt_name, variables, schema)`. Loads `config/prompts/<style>/<prompt_name>.md`, fills variables, calls the Anthropic Messages API with the model from config (default `claude-sonnet-5-5`), asks for JSON only, extracts the first JSON object or array even if wrapped in text or code fences, validates it against a pydantic model, and on a validation failure retries once with the error appended. Caches each response in the job folder keyed by a hash of prompt + variables, so reruns cost nothing. Logs token usage per call into `llm_usage`.
6. **`core/ffmpeg.py`**: `check_installed()`, `probe(path)` returning duration, width, height, fps, audio presence, and `run(args, job)`, which raises `StageError` with the last 20 lines of stderr on failure.
7. **`pipeline.py`**: `run_pipeline(settings, job_id=None)`. With no job id, it runs Scout, then every pending job through the stage list in Part A order. Stops a job at the first failed stage, records the error, and moves to the next job. Stages not yet built raise `NotImplementedError` and are reported clearly as "not built yet".
8. **`cli.py`**: `shorts init` (creates folders, DB, copies `.env.example` → `.env` if missing), `shorts run [--job ID] [--until STAGE]`, `shorts stage NAME --job ID [--force]`, `shorts jobs` (table of jobs and stage status), `shorts review`, `shorts quota`, `shorts doctor` (checks Python, FFmpeg, config, API key presence, OAuth files, and prints what is missing).
9. **README.md**: write the full setup guide described in Part D now, marking sections for unbuilt agents as "coming soon".

### Done when

- `uv run shorts init` and `uv run shorts doctor` work on a clean clone.
- `uv run shorts jobs` shows an empty table, and `uv run pytest` passes (config loading, DB creation, stage skip and retry logic, atomic writes, JSON extraction in `llm.py` with a mocked client).
- No real API calls happen in tests.
- Everything is committed and pushed to `main` on `origin`.
- Stop and summarize what you built, what you assumed, and anything I need to decide. Do not start on Agent 1.

---

## Part C: Agent prompts

> Start a new Claude Code session for each agent. Paste the shared preface first, then the agent's prompt.

### Shared preface (paste before every agent prompt)

> Read `docs/BUILD_PROMPTS.md` (Parts A, B and D) and the existing code in `shorts/core/` before starting. Build only the agent named below. Use the shared core (`Stage`, `StageError`, `llm.call_json`, `ffmpeg.run`, `db` helpers, config) and don't duplicate it. Add any new config keys to both the pydantic models and `config/config.yaml`, with comments. Write tests that need no network and no real API keys. You have full editorial access to the repo (https://github.com/isiahhart011-cyber/Youtube-Shorts). When done, run the full test suite, update the README section for this agent, commit, push to `main`, and stop with a summary of what you built, what you assumed and what I should check.

---

### Agent 1: Scout (content discovery)

**Purpose:** find new source videos from sources the user is allowed to use, and create one job per new video.

**Inputs:** `sources:` in config. Each source has `type`, `name`, `rights` (`own`, `permission` or `cc-by`) and type-specific fields.

**Source types to support now:**

1. `local_folder`: watch `data/inbox/` (or a configured path) for `.mp4 .mov .mkv .webm`. Ignore files still being written (size unchanged for 5 s).
2. `url_list`: a text file of video URLs, one per line, downloaded later by Ingest with yt-dlp.
3. `youtube_channel`: a channel or playlist URL. Use `yt-dlp --flat-playlist --dump-json` to list videos, filtered by `min_duration_s`, `max_duration_s`, `published_after` and `max_new_per_run`. Intended for the user's own channel or channels they have written permission for.

**Behavior:**

- Deduplicate by a stable key: the file's SHA-256 of the first 10 MB plus its size for local files, and the canonical video ID for URLs. Never create a second job for a known key.
- Refuse any source without `rights`, with a `StageError` hint telling the user to add it.
- Record each found item in `sources_seen` and create a `jobs` row with status `pending`, the source type, the location and the rights value.
- Respect `scout.max_new_jobs_per_run` (default 3) so a big channel doesn't flood the queue.
- `shorts stage scout` runs it alone; `shorts run` runs it first.

**Leave for later (stub with clear TODOs):** podcast RSS feeds with video enclosures, cloud buckets, and an optional LLM relevance filter that reads titles and descriptions against `channel.niche`.

**Done when:** dropping a test video into `data/inbox/` and running `shorts stage scout` creates exactly one job, running it again creates none, a source without `rights` fails with a clear message, and the yt-dlp listing is tested with a recorded JSON fixture.

---

### Agent 2: Ingest (fetch, probe, transcribe)

**Purpose:** turn a pending job into a local video file, audio file and timestamped transcript.

**Steps:**

1. **Fetch:** copy local files into `data/jobs/<job_id>/source.<ext>` (hard-link if possible). Download URLs with yt-dlp as the best MP4 at or below 1080p with audio, writing to the same path. Save yt-dlp's info JSON next to it.
2. **Probe:** use `core.ffmpeg.probe`. Fail clearly if there's no audio track, the video is shorter than `clip.min_seconds`, or it's longer than `ingest.max_source_minutes` (default 180).
3. **Audio:** extract 16 kHz mono WAV with FFmpeg to `audio.wav`.
4. **Transcribe:** use `faster-whisper` with `word_timestamps=True` and VAD filtering on. Model, device and compute type come from config (`ingest.whisper_model`, default `small` on CPU and `large-v3` on CUDA; `auto` picks by checking for CUDA). Use an existing subtitle file instead if one sits next to the source with the same name (`.srt` or `.vtt`), as autoclip does.
5. **Outputs:**
   - `transcript.json`: list of segments `{id, start, end, text, words: [{start, end, word, prob}]}` plus language and duration.
   - `transcript.srt`: the same as SRT, used by the Clip Selector prompts.
6. Split long transcripts into chunks of about `clip_selector.chunk_minutes` (default 25), cutting only between segments, and write `chunks.json` with each chunk's time range.

**Errors to handle clearly:** yt-dlp missing or failing (show its message), disk space under 2 GB free, Whisper model download failure, unsupported codec.

**Done when:** the fixture video (with a short spoken TTS line or a known WAV mixed in, generated in the test) produces a transcript with word timings, reruns skip all finished steps, and `--force` redoes them.

---

### Agent 3: Clip Selector

**Purpose:** pick the best standalone 15 to 60 second moments. This follows the approach in [autoclip](https://github.com/zhouxiaoka/autoclip) (MIT): reimplement the ideas, don't copy code.

**Pipeline (each step caches its output in the job folder):**

1. **`topics.py`:** for each transcript chunk, call `llm.call_json("topics", …)` to list the distinct topics discussed: `[{title, key_points[], approx_start, approx_end}]`. Cover the whole chunk; 2 to 6 topics per 25-minute chunk.
2. **`locate.py`:** for each chunk, send the topics plus that chunk's SRT and ask for each topic's exact `start_time` and `end_time`. The prompt must say: start at the first core sentence of the topic, skipping greetings and filler; end at the end of the last sentence that completes the point; never stretch the end into the next question or topic; never default the end to the chunk end; split a topic that runs past `clip.max_seconds` at a natural pause.
3. **`score.py`:** batch the located candidates and ask for `final_score` (0.0 to 1.0) and a `reason` (15 to 30 words). The rubric: hook strength in the first 3 seconds, information value, emotional pull, shareability (a quotable line), and a complete start and end. Also return `hook_line`: the strongest sentence in the clip, used later for overlay text. Add any `analytics_bonus` from the Analyst (0 until that agent exists).
4. **`refine.py`** (plain code, no LLM):
   - Snap each start to the nearest segment start within `clip_selector.snap_window_s` (default 2.0), and each end to the nearest segment end.
   - If shorter than `clip.min_seconds`, extend forward a segment at a time while gaps stay under 1.5 s; if still short, drop it.
   - If longer than `clip.max_seconds`, trim at the last segment end that fits.
   - Drop candidates overlapping a better-scored one by more than 30%.
   - Keep those with score ≥ `clip_selector.min_score` (default 0.7), best first, up to `clip_selector.max_clips_per_source` (default 3).
5. **`fallback.py`:** if the LLM steps fail after retries, or `clip_selector.mode: local`, pick windows by speech density (words per second from the transcript) and loudness (FFmpeg `astats` RMS per second), then run them through `refine.py`. Mark these clips `selected_by: fallback`.

**Outputs:** rows in `clips` (`start_s`, `end_s`, `score`, `reason`, `hook_line`, `selected_by`, `status: selected`) and `clips.json` in the job folder.

**Prompts:** write `config/prompts/default/topics.md`, `locate.md` and `score.md` in English. Each has a role line, input format, rules, output JSON schema and one short example. Prompts may only use transcript content and must not invent facts.

**Done when:** with a mocked LLM returning fixed JSON, the selector produces correct snapped and trimmed clips; `refine.py` has table-driven tests for the short, long, overlap and threshold cases; the fallback picks a window on the fixture; and a live run on a real video (manual, documented in the README) prints a readable table of picks with reasons.

---

### Agent 4: Editor

**Purpose:** turn each selected clip into a finished 1080x1920 Short.

**Modules:**

1. **`cut.py`:** frame-accurate cut of `[start_s − 0.1, end_s + 0.2]` (re-encode, don't stream-copy). Optional silence trimming: remove gaps between words longer than `editor.max_pause_s` (default 0.6), leaving 0.15 s of air, using the word timings. Rebuild a word list with new timings for captions.
2. **`reframe.py`** (shot-aware, following autoclip):
   - Split the clip into shots with FFmpeg's scene-change score (`select='gt(scene,0.3)'`, threshold in config).
   - In each shot, sample about 1 frame per second and detect faces with OpenCV's YuNet model (`cv2.FaceDetectorYN`, ONNX file downloaded once into `assets/models/`, licence noted in README).
   - One face: crop centered on it, smoothed with an exponential moving average so the camera eases rather than jumps; if the face barely moves, use a fixed crop for the shot.
   - No face: center crop. Two or more faces: largest face for now (TODO later: active speaker by mouth motion, as autoclip does).
   - Output a crop plan `[{shot_start, shot_end, x_keyframes}]` and apply it with FFmpeg (`crop` with a time-based expression or `sendcmd`), then scale to 1080x1920.
   - `editor.reframe_mode: center` turns all of this off.
3. **`captions.py`:** write an `.ass` file with `pysubs2` from the word timings: 2 to 4 words per caption line, style from config (font, size, primary and highlight colors, outline, position about 70% down). Current word highlighted (karaoke style). Optional hook text from `hook_line` as a second layer for the first `editor.hook_seconds` (default 2.5 s) at the top.
4. **`audio.py`:** two-pass `loudnorm` to `editor.target_lufs` (default −14 LUFS, true peak −1.5 dB). Optional music bed from `assets/music/` mixed under speech with `sidechaincompress` ducking, off by default.
5. **`render.py`:** one FFmpeg pass combining crop, scale, the `ass` subtitle filter and the audio chain. H.264 (`libx264`, CRF 20, `preset medium`, `yuv420p`), AAC 192 kbps, 30 fps, `+faststart`. Output `renders/<clip_id>.mp4` and a `renders/<clip_id>.json` with the exact command and settings.

**Checks after rendering:** probe the output and fail if it isn't 1080x1920, is over 60 s or under `clip.min_seconds`, or has no audio.

**Done when:** the fixture clip renders to a valid 1080x1920 file with burned captions; crop-plan smoothing is unit tested with synthetic face boxes; rerunning skips finished renders; and changing caption style in config plus `--force` re-renders without any LLM calls.

---

### Agent 5: Metadata Writer

**Purpose:** write publish-ready metadata for each rendered clip.

**Behavior:**

- Call `llm.call_json("metadata", …)` with the clip transcript, `reason`, `hook_line`, `channel.name`, `channel.niche`, `channel.tone` and `metadata.extra_hashtags`. Return `{title, description, hashtags[], title_alternatives[2]}`.
- Validate in code: title 1 to 100 characters (target under 60), no ALL-CAPS titles, no misleading claims not in the transcript, description under 5,000 characters with a one-line summary first, 3 to 5 hashtags, and `#Shorts` always included. Strip `<` and `>` (YouTube rejects them). Retry once with the validation errors if any rule fails.
- Thumbnail frame: sample 12 frames across the first half of the render, score each by sharpness (variance of Laplacian), face present and eyes open (YuNet), and save the best as `renders/<clip_id>_thumb.jpg`. Note in the README that custom thumbnails may not show in the Shorts feed.
- Save to the `clips` row and `renders/<clip_id>_meta.json`.

**Done when:** validation rules have unit tests (too long, missing #Shorts, angle brackets), a mocked LLM run writes valid metadata, and thumbnail picking selects the sharp frame from a synthetic blur/sharp set.

---

### Agent 6: Reviewer (automated checks + human gate)

**Purpose:** catch problems before a human looks, then get approval.

**1. Automated checks (`checks.py`, no LLM):**

- File: 1080x1920, 9:16, 15 to 60 s, has audio, loudness within ±2 LU of target, no long black or frozen stretch (FFmpeg `blackdetect` and `freezedetect`).
- Captions: the `.ass` file covers at least 90% of spoken words.
- Edges: the clip starts at a segment start and ends at a segment end (no cut-off sentence).
- Metadata: passes the Metadata Writer's rules.
- Duplicates: no approved or uploaded clip from the same source overlaps it by more than 50%.

**2. LLM check (`llm_check.py`):** send transcript, title, description and the checks' results. Ask for `{verdict: pass|warn|fail, issues[], suggested_title?}`, looking for clips that make no sense without earlier context, titles that overpromise, and sensitive content (medical, financial or legal advice, personal data, harassment) that needs a human.

**3. Human gate (`gate.py`):**

- `review.auto_approve: false` (default): failed checks set `status: rejected_auto` with reasons; others go to `pending_review`.
- `shorts review` shows each pending clip in a rich table (title, duration, score, reason, check warnings), opens the video in the system player, and offers: approve, reject (with a note), edit title or description, pick an alternative title, or skip. Decisions are stored with a timestamp.
- `review.auto_approve: true`: clips with all checks passing and an LLM verdict of `pass` are approved automatically; `warn` still goes to a human.
- Stub, behind `review.notify: discord`, for a Discord webhook message with the thumbnail and title (sending only; approval stays in the CLI for now).

**Done when:** each automated check has a test with a deliberately broken fixture, the gate's status changes are tested, and `shorts review` works end to end on a real render.

---

### Agent 7: Poster (YouTube upload)

**Purpose:** upload approved Shorts safely within quota.

**Setup and auth:**

- Use `google-api-python-client`, `google-auth-oauthlib` and `google-auth-httplib2`. Scopes: `https://www.googleapis.com/auth/youtube.upload` (add `youtube.readonly` only if needed to confirm processing status).
- `shorts auth youtube` runs the installed-app OAuth flow using `secrets/client_secret.json` and saves the token to `secrets/token.json`. Refresh it automatically; if the refresh fails, raise a `StageError` with the hint to rerun `shorts auth youtube`. The README must explain that while the OAuth consent screen is in Testing mode, refresh tokens expire after about 7 days.

**Upload:**

- `videos.insert` with a resumable `MediaFileUpload` (chunk size 8 MB), retrying 5xx errors and dropped connections with backoff.
- Body: `snippet.title`, `snippet.description` (hashtags appended), `snippet.tags`, `snippet.categoryId` from config, `snippet.defaultLanguage`; `status.privacyStatus` from `poster.privacy` (default `private`); `status.selfDeclaredMadeForKids` from config; `status.containsSyntheticMedia` from config.
- Scheduling: when `poster.schedule` has slots (for example `["09:00", "17:00"]` with a time zone), set `privacyStatus: private` and `publishAt` to the next free slot in UTC ISO 8601. Never schedule two clips in one slot.
- Thumbnail: call `thumbnails.set` only when `poster.set_thumbnail: true` (costs 50 units).
- Log video ID, URL (`https://youtube.com/shorts/<id>`), status and scheduled time in `uploads`, and print them.

**Quota ledger:** Google's docs (checked 2026-12-16) give `videos.insert` its own bucket of 100 calls a day at 1 unit each, plus 10,000 units a day for other calls (`thumbnails.set` costs 50). Days reset at midnight Pacific time. Record every call in `quota_ledger` with its bucket and cost. Before each upload, refuse if the next call would pass `poster.daily_upload_limit` (default 10, user-set safety limit) or either Google limit. `shorts quota` shows today's use. Keep the costs in config so they're easy to update if Google changes them.

**Safety:** `poster.dry_run: true` logs the full request body and skips the API call. Uploads only clips with `status: approved`. Never deletes or edits existing videos.

**Done when:** the request body and slot scheduling are unit tested with a mocked client, the quota ledger is tested across a Pacific-midnight boundary, dry run works, and one real private upload succeeds manually following the README.

---

### Agent 8: Analyst (later phase, build after the first real uploads)

**Purpose:** learn what works and feed it back into clip selection.

- Add scope `https://www.googleapis.com/auth/yt-analytics.readonly`; reuse the Poster's auth.
- Daily, for uploads 2 to 28 days old, pull views, average view duration, average view percentage, likes, comments and subscribers gained from the YouTube Analytics API. Store snapshots in `analytics`.
- Compute a per-clip performance score (views relative to the channel's median Short plus average view percentage).
- Every 20 new data points, ask the LLM to compare top and bottom performers' transcripts, scores and reasons, and write `config/prompts/<style>/learned_notes.md`, which `score.md` includes. Keep the last 5 versions.
- Optional numeric feedback: `analytics_bonus` per topic keyword, capped at ±0.1.
- `shorts report` prints a table of recent Shorts with performance.

**Done when:** API responses are mocked from recorded fixtures, the score math is tested, and the learned notes file is versioned.

---

## Part D: Shared reference

### D1. `config/config.yaml` (starting values)

```yaml
channel:
  name: "My Channel"
  niche: "podcast highlights"        # ASSUMED, change me
  tone: "clear, curious, no clickbait"
  language: "en"
  prompt_style: "default"            # folder under config/prompts/

sources:
  - type: local_folder
    name: inbox
    path: data/inbox
    rights: own                      # own | permission | cc-by (required)
  # - type: youtube_channel
  #   name: my-long-form-channel
  #   url: https://www.youtube.com/@yourchannel/videos
  #   rights: own
  #   min_duration_s: 600
  #   published_after: 2026-01-01
  #   max_new_per_run: 2

scout:
  max_new_jobs_per_run: 3

ingest:
  whisper_model: auto                # auto | small | medium | large-v3
  device: auto                       # auto | cpu | cuda
  max_source_minutes: 180

clip:
  min_seconds: 15
  max_seconds: 60

clip_selector:
  mode: llm                          # llm | local
  chunk_minutes: 25
  snap_window_s: 2.0
  min_score: 0.7
  max_clips_per_source: 3

llm:
  model: claude-sonnet-5-5
  max_tokens: 4000
  temperature: 0.3

editor:
  reframe_mode: auto                 # auto | center
  scene_threshold: 0.3
  max_pause_s: 0.6
  trim_silences: true
  target_lufs: -14
  hook_text: true
  hook_seconds: 2.5
  music: false
  captions:
    font: "Montserrat ExtraBold"
    size: 72
    color: "&H00FFFFFF"
    highlight_color: "&H0000E5FF"
    outline: 4
    words_per_line: 3
    position_pct: 70

metadata:
  extra_hashtags: []

review:
  auto_approve: false
  notify: none                       # none | discord

poster:
  privacy: private                   # private | unlisted | public
  dry_run: true
  category_id: "22"                  # People & Blogs
  made_for_kids: false
  contains_synthetic_media: false
  set_thumbnail: false
  daily_upload_limit: 10
  schedule:
    timezone: "America/New_York"     # ASSUMED, change me
    slots: []                        # e.g. ["09:00", "17:00"]
  quota:
    upload_bucket_per_day: 100
    default_units_per_day: 10000
    cost_thumbnail_set: 50
```

### D2. `.env.example`

```text
ANTHROPIC_API_KEY=
DISCORD_WEBHOOK_URL=
# Google OAuth files go in secrets/: client_secret.json (downloaded), token.json (created by `shorts auth youtube`)
```

### D3. SQLite tables

| Table | Key columns |
|---|---|
| `schema_version` | `version` |
| `sources_seen` | `key` (unique), `source_name`, `location`, `rights`, `first_seen_at` |
| `jobs` | `id`, `source_key`, `source_type`, `location`, `rights`, `status` (pending, running, done, failed), `created_at`, `updated_at` |
| `stage_runs` | `id`, `job_id`, `clip_id` (nullable), `stage`, `status` (running, done, failed, skipped), `started_at`, `finished_at`, `error`, `hint` |
| `clips` | `id`, `job_id`, `start_s`, `end_s`, `score`, `reason`, `hook_line`, `selected_by`, `render_path`, `thumb_path`, `title`, `description`, `hashtags`, `status` (selected, rendered, described, pending_review, approved, rejected, rejected_auto, uploaded), `review_note`, `reviewed_at` |
| `uploads` | `id`, `clip_id`, `video_id`, `url`, `privacy`, `publish_at`, `status`, `uploaded_at`, `error` |
| `quota_ledger` | `id`, `pacific_date`, `bucket` (uploads, default), `method`, `units`, `at` |
| `llm_usage` | `id`, `job_id`, `prompt`, `model`, `input_tokens`, `output_tokens`, `cached`, `at` |
| `analytics` | `id`, `video_id`, `snapshot_date`, `views`, `avg_view_duration_s`, `avg_view_pct`, `likes`, `comments`, `subs_gained` |

### D4. README sections

1. What it does (the agent diagram from Part A).
2. Install: Python 3.11+, `uv`, FFmpeg (macOS `brew install ffmpeg`, Windows `winget install Gyan.FFmpeg`, Ubuntu `apt install ffmpeg`), yt-dlp, `uv sync`, `shorts init`, `shorts doctor`.
3. Anthropic API key in `.env`.
4. Google Cloud setup: create a project, enable YouTube Data API v3 (and YouTube Analytics API later), configure the OAuth consent screen (External, add yourself as a test user), create an OAuth client of type Desktop app, download it as `secrets/client_secret.json`, run `shorts auth youtube`. Explain the 7-day token expiry in Testing mode and how to publish the app for personal use.
5. Quota: the limits from the Poster section, what `shorts quota` shows, and a link to Google's quota calculator page.
6. First run: put one video in `data/inbox/`, run `shorts run --until reviewer`, then `shorts review`, then set `poster.dry_run: false` and run `shorts stage poster`.
7. Config reference (every key, one line each).
8. Troubleshooting: FFmpeg not found, Whisper slow on CPU, OAuth errors, quota exceeded, upload stuck processing.
9. Credits: autoclip (MIT) for the clip-finding and framing approach; YuNet model licence; font licence.

### D5. Rules for every session

- Never commit `.env`, `secrets/`, `data/` or model files.
- Never upload anything public unless `poster.privacy` says so and the clip is approved.
- Process only sources with a `rights` value.
- Prefer small, readable modules over clever abstractions. Every public function gets a docstring and type hints.
- When something is ambiguous, choose the simplest option, write it down in the session summary, and keep going.
