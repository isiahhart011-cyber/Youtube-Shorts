# YouTube Shorts pipeline

Turns long-form videos into finished 1080x1920 YouTube Shorts and uploads them, with a human approval step in between.

## 1. What it does

```
Scout → Ingest → Clip Selector → Editor → Metadata Writer → Reviewer → Poster → Analyst ↺ Clip Selector
```

| Agent | Job | Uses Claude? |
|---|---|---|
| Scout | Finds new videos in `data/inbox/`, a URL list or a channel you own, one job per video | No |
| Ingest | Copies or downloads the video, extracts audio, transcribes with word timings (faster-whisper) | No |
| Clip Selector | Finds topics, places exact cut points, scores them 0 to 1, repairs lengths; local fallback with no LLM | Yes |
| Editor | Cuts, trims pauses, face-tracked 9:16 crop, animated captions, hook text, loudness to −14 LUFS | No |
| Metadata Writer | Title, description, hashtags (always `#Shorts`), thumbnail frame | Yes |
| Reviewer | Automatic checks (size, length, loudness, black/frozen frames, captions, cut-off sentences, duplicates), an LLM check, then the approval gate | Yes (check only) |
| Poster | Uploads approved clips as private or scheduled, tracks quota | No |
| Analyst | Pulls views, watch % and likes per Short, scores each one, and feeds what works back into the Clip Selector | Yes (lessons every 20 Shorts) |

Every stage is resumable: finished work is skipped, a failed stage can be retried alone, and `--force` redoes it. Job state lives in `data/shorts.db` (SQLite). Each job has a folder `data/jobs/<id>/` with its transcript, clips, renders and a `job.log`.

Each agent lives in its own folder under `shorts/stages/`:

```text
shorts/
├── cli.py, pipeline.py        # `shorts` command and run_pipeline()
├── core/                      # config, database, stage runner, Claude client, FFmpeg helpers
└── stages/
    ├── scout/                 # Agent 1
    ├── ingest/                # Agent 2
    ├── clip_selector/         # Agent 3: topics, locate, score, refine, fallback
    ├── editor/                # Agent 4: cut, reframe, captions, audio, render
    ├── metadata/              # Agent 5
    ├── reviewer/              # Agent 6: checks, llm_check, gate
    ├── poster/                # Agent 7
    └── analyst/               # Agent 8 (later)
```

The full design and the per-agent specs are in [docs/BUILD_PROMPTS.md](docs/BUILD_PROMPTS.md).

## 2. Install

1. **Python 3.11+** and **uv**: install uv from https://docs.astral.sh/uv/getting-started/installation/ (Windows PowerShell: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`).
2. **FFmpeg**:
   - macOS: `brew install ffmpeg`
   - Windows: `winget install Gyan.FFmpeg` (then open a new terminal)
   - Ubuntu: `sudo apt install ffmpeg`
3. Get the code and install the Python packages (this also installs yt-dlp):
   ```bash
   git clone https://github.com/isiahhart011-cyber/Youtube-Shorts.git
   cd Youtube-Shorts
   uv sync
   uv run shorts init
   uv run shorts doctor
   ```
   `doctor` lists anything still missing.
4. Optional caption font: download **Montserrat ExtraBold** (SIL Open Font License) from https://fonts.google.com/specimen/Montserrat and put `Montserrat-ExtraBold.ttf` in `assets/fonts/`. Without it a system bold font is used.

The face model (OpenCV YuNet, about 230 KB) downloads itself into `assets/models/` on the first render.

## 3. Anthropic API key

Open `.env` (created by `shorts init`) and set `ANTHROPIC_API_KEY=`. Create a key at https://console.anthropic.com/. `.env` is git-ignored; never commit it.

Without a key the Clip Selector falls back to its local picker, but metadata and the LLM review need the key.

### Or: no API key, run Eddie inside Claude Code (uses your Claude plan)

Set `llm.provider: claude_code` in `config/config.yaml`. Then every LLM question (clip topics, exact clip times, scores,
titles/descriptions/hashtags, review) is written to `data/jobs/<id>/claude_inbox/<name>-<hash>.md` and the stage stops with
"waiting for Claude Code". Claude Code reads the question, writes its JSON answer to the path named in the file
(`data/jobs/<id>/llm_cache/<name>-<hash>.json`), and reruns the pipeline (`uv run shorts run --job <id>`; finished stages are skipped).
Answers are cached, so each question is asked once. Ask Claude Code: "run Eddie on data/inbox/<video> and answer his questions".

### Which keys Eddie needs

| Task | Needs |
|---|---|
| Download, transcribe, cut, reframe, captions | nothing (FFmpeg + a one-time speech-to-text model download from huggingface.co) |
| Pick clips, write titles/hashtags, review | `ANTHROPIC_API_KEY`, **or** `llm.provider: claude_code` |
| Post to YouTube | Google Cloud OAuth client (`secrets/client_secret.json`) + one sign-in (`shorts auth youtube`), see section 4 |
| Discord review pings (optional) | `DISCORD_WEBHOOK_URL` |

## 4. Google Cloud and YouTube setup

Click-by-click guide: [docs/YOUTUBE_SETUP.md](docs/YOUTUBE_SETUP.md). Short version:

1. Go to https://console.cloud.google.com/ and create a project.
2. **APIs & Services → Library**: enable **YouTube Data API v3** and **YouTube Analytics API** (the Analyst reads your views with it).
3. **APIs & Services → OAuth consent screen**: choose **External**, fill in the app name and your email, and add yourself under **Test users**.
4. **APIs & Services → Credentials → Create credentials → OAuth client ID**, type **Desktop app**. Download the JSON and save it as `secrets/client_secret.json`.
5. Run `uv run shorts auth youtube`. A browser opens; sign in with the account that owns your channel. The token is saved to `secrets/token.json` (git-ignored).

**Token expiry:** while the consent screen is in **Testing** mode, Google expires refresh tokens after about 7 days, and you'll need to rerun `shorts auth youtube`. To stop that, publish the app (**OAuth consent screen → Publish app**). For personal use you can publish without verification; you'll see an "unverified app" warning when you sign in, which is fine for your own account.

**Private uploads:** Google's docs have said that videos uploaded from unverified API projects created after July 28, 2020 are locked to private until the project passes an audit. Newer docs say this restriction is relaxed, so check the current [YouTube API Services audit](https://support.google.com/youtube/contact/yt_api_form) page. The pipeline defaults to `private` either way, so you can publish from YouTube Studio by hand.

## 5. Quota

As of Google's docs checked 2026-12-16: `videos.insert` has its own bucket of 100 calls a day at 1 unit each; other calls share 10,000 units a day (`thumbnails.set` costs 50). Days reset at midnight Pacific time. See Google's [quota calculator](https://developers.google.com/youtube/v3/determine_quota_cost).

Every call is written to the `quota_ledger` table. Before each upload the Poster refuses if it would pass `poster.daily_upload_limit` (your own safety limit, default 10) or a Google limit. `uv run shorts quota` shows today's use.

## 6. First run

```bash
# 1. put one video in data/inbox/ (you must own it or have permission)
uv run shorts run --until reviewer   # scout, ingest, pick, edit, describe, check
uv run shorts jobs                   # status per stage, with any error and hint
uv run shorts review                 # watch each clip, approve / reject / edit title
# 2. in config/config.yaml set poster.dry_run: false
uv run shorts stage poster --job 1   # uploads approved clips as private
```

The first transcription downloads a Whisper model (about 500 MB for `small`). On CPU expect roughly real time or slower for long videos.

To check the Clip Selector on a real video, run `uv run shorts run --until clip_selector -v` and read the table of picks with reasons in the output (also in `data/jobs/<id>/clips.json`).

Useful commands:

| Command | What it does |
|---|---|
| `shorts init` | Create folders, database and `.env` |
| `shorts doctor` | Check Python, FFmpeg, config, key, OAuth files |
| `shorts run [--job ID] [--until STAGE] [--force]` | Run the pipeline |
| `shorts stage NAME --job ID [--force]` | Run one stage (`scout` needs no job) |
| `shorts jobs` | Table of jobs and stage status |
| `shorts review` | Human approval gate |
| `shorts quota` | Today's YouTube API use |
| `shorts dashboard` | Start Eddie the Editor, the web dashboard |
| `shorts analyze [--learn]` | Analyst: pull views and retention now; `--learn` rewrites the lessons now |
| `shorts report` | Your recent Shorts with views, watch %, score and the lessons learned |
| `shorts auth youtube` | Sign in to YouTube (uploads + reading analytics) |
| `-v` (before the command) | Debug output, including every FFmpeg command |

## 6a. The Analyst: learning from your views

Once a Short has been live for 2 days, the Analyst pulls its numbers from the YouTube Analytics API every day until it is 28 days old: views, average view duration and percentage, likes, comments and subscribers gained (`analytics` table, one snapshot a day).

- **Score:** each Short gets a 0-1 performance score: half reach (views against your channel's median Short, on a log scale, so the median is 0.5 and 4x the median is 1.0) and half retention (average % watched, capped at 100).
- **Feedback:** the Clip Selector's scoring prompt sees your best and weakest Shorts with their numbers. After every 20 newly measured Shorts, Claude compares the best and worst and writes `config/prompts/<style>/learned_notes.md` (the last 5 versions are kept) plus `keyword_bonus.json`, topic words that nudge a clip's score up or down by at most 0.1. Both are git-ignored because they are about your channel.
- **When it runs:** at the end of every `shorts run` (once a day, only if you're signed in and something was really uploaded), with `shorts analyze`, or with **Pull stats now** in the dashboard. On Windows you can schedule `uv run shorts analyze` daily with Task Scheduler.
- **Quota:** the Analytics API has its own quota, separate from uploads; one daily pull is one request per 200 Shorts.

## 6b. Eddie the Editor (dashboard)

The easiest way to run the pipeline. Start it and your browser opens:

```bash
uv run shorts dashboard              # http://127.0.0.1:8000 ; --port 8080, --no-open
```

1. Paste a YouTube link, pick your rights (`own`, `permission` or `cc-by`) and where to stop, then press **Start Eddie**.
2. Watch the six agent cards light up as Ingest, Clip Selector, Editor, Metadata Writer, Reviewer and Poster work. The pipeline lanes and the live activity terminal show every step; a failed stage shows its error, a hint and a **Retry** button. **Redo** on an agent card runs that agent again for the selected video.
3. In **Ready to post**, click a Short to open the big player: the video with its burned-in captions, the caption lines in sync (click to jump, Copy, download .srt) and the post caption (title, description, hashtags) ready to copy. Then **Approve**, **Reject** or **Edit** the title and description (alternative titles are one click).
4. **Post to YouTube** uploads approved clips through the Poster (dry run until you set `poster.dry_run: false`).
5. **What's working** shows the Analyst's numbers for every posted Short (views, how they compare with your typical Short, % watched, likes, new subscribers, a 0-1 score) and the lessons it has learned. **Pull stats now** fetches today's numbers.

The dashboard uses the same database and stages as the CLI, so `shorts jobs` and `shorts review` see the same work. It listens only on your computer by default and has no login. Opened without the server (for example as a hosted page), it runs a demo with sample data. Plan and build prompt: [docs/DASHBOARD_BUILD_PROMPT.md](docs/DASHBOARD_BUILD_PROMPT.md).

## 7. Config reference (`config/config.yaml`)

| Key | Meaning |
|---|---|
| `channel.name / niche / tone / language` | Used in prompts and metadata; `language` also sets Whisper's language |
| `channel.prompt_style` | Folder under `config/prompts/` to read prompts from |
| `sources[]` | Where videos come from: `type` (`local_folder`, `url_list`, `youtube_channel`), `name`, `rights` (`own`, `permission`, `cc-by`, required), `path` or `url`, and for channels `min_duration_s`, `max_duration_s`, `published_after`, `max_new_per_run` |
| `scout.max_new_jobs_per_run` | Cap on new jobs per run |
| `scout.settle_seconds` | A file must keep the same size this long before it's picked up |
| `ingest.whisper_model` | `auto` (small on CPU, large-v3 on GPU), or a model name |
| `ingest.device` | `auto`, `cpu` or `cuda` |
| `ingest.max_source_minutes` | Refuse longer sources |
| `ingest.min_free_gb` | Refuse to start with less free disk |
| `clip.min_seconds / max_seconds` | Short length limits (max 60) |
| `clip_selector.mode` | `llm` or `local` (no API calls) |
| `clip_selector.chunk_minutes` | Transcript chunk size sent to Claude |
| `clip_selector.snap_window_s` | How far cut points may move to snap to a sentence |
| `clip_selector.min_score` | Minimum LLM score to keep a clip |
| `clip_selector.max_clips_per_source` | Clips per video |
| `llm.model / max_tokens` | Claude model (default `claude-sonnet-5-5`) and reply length |
| `editor.reframe_mode` | `auto` (face-tracked) or `center` |
| `editor.scene_threshold` | Shot-cut sensitivity |
| `editor.trim_silences / max_pause_s` | Remove pauses longer than this |
| `editor.target_lufs / true_peak_db` | Loudness target |
| `editor.hook_text / hook_seconds` | Show the hook line at the top for the first seconds |
| `editor.music / music_volume` | Ducked music bed from `assets/music/` |
| `editor.crf / preset / fps` | Encoder settings |
| `editor.captions.*` | Font, size, colours (`&HAABBGGRR`), outline, words per line, vertical position |
| `metadata.extra_hashtags` | Hashtags to suggest to the writer |
| `review.auto_approve` | Approve clips that pass every check and get an LLM `pass` |
| `review.notify` | `none` or `discord` (needs `DISCORD_WEBHOOK_URL` in `.env`) |
| `review.open_player` | Open each clip in your video player during `shorts review` |
| `poster.privacy` | `private`, `unlisted` or `public` |
| `poster.dry_run` | Log the upload request instead of sending it |
| `poster.category_id / made_for_kids / contains_synthetic_media` | YouTube video settings |
| `poster.set_thumbnail` | Upload the picked thumbnail (50 quota units) |
| `poster.daily_upload_limit` | Your own daily cap |
| `poster.schedule.timezone / slots` | Publish times like `["09:00", "17:00"]`; uploads go private with `publishAt` |
| `poster.quota.*` | Google's limits and costs, editable if Google changes them |
| `analyst.enabled` | Pull stats once a day at the end of `shorts run` |
| `analyst.min_age_days / max_age_days` | Measure Shorts from 2 to 28 days after they go live |
| `analyst.learn_every` | Rewrite the lessons after this many newly measured Shorts (default 20) |
| `analyst.keep_versions` | Old lesson files kept in `config/prompts/<style>/learned_notes_history/` |
| `analyst.max_keyword_bonus` | Most a topic keyword can raise or lower a clip's score (default 0.1) |

## 8. Troubleshooting

- **FFmpeg not found:** install it (step 2) and open a new terminal; `ffmpeg -version` must work.
- **`shorts` not found:** run it as `uv run shorts ...` from the repo folder.
- **Whisper is slow:** use `ingest.whisper_model: base` or `tiny` for drafts, or a CUDA GPU. Or put an `.srt` file next to the video with the same name and it's used instead.
- **Face model download fails:** download `face_detection_yunet_2023mar.onnx` from https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet into `assets/models/`. Or set `editor.reframe_mode: center`.
- **OAuth errors / "sign-in expired":** rerun `uv run shorts auth youtube`; check you're a test user on the consent screen.
- **Analyst says "doesn't allow this yet" or 403:** enable **YouTube Analytics API** in Google Cloud, then rerun `uv run shorts auth youtube` and allow every permission.
- **Quota exceeded:** wait for midnight Pacific; `shorts quota` shows use.
- **Upload stuck processing:** YouTube can take minutes to process; check YouTube Studio. The video id and URL are in `shorts jobs` and the `uploads` table.
- **A stage failed:** `shorts jobs` shows the error and a hint; `data/jobs/<id>/job.log` has the details. Fix it and rerun `shorts run --job <id>`.

## 9. Credits

- [autoclip](https://github.com/zhouxiaoka/autoclip) (MIT, Copyright (c) 2024 AutoClip Team): the clip-finding approach and the Editor's shot-aware framing, cut detection and two-pass loudness code, copied and adapted in `shorts/stages/editor/reframe.py` and `audio.py`. Licence in `shorts/stages/editor/AUTOCLIP_LICENSE`.
- [OpenCV YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) face detector (MIT).
- Montserrat font (SIL Open Font License), if you add it.
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (MIT), [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense), FFmpeg.

## Development

```bash
uv run pytest        # no network or API keys needed; test videos are generated with FFmpeg
```

Rules: never commit `.env`, `secrets/`, `data/` or model files; only process sources with a `rights` value.
