"""Typed settings loaded from config/config.yaml and .env."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from shorts.core.errors import ConfigError

Rights = Literal["own", "permission", "cc-by"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChannelConfig(_Strict):
    name: str = "My Channel"
    niche: str = "podcast highlights"
    tone: str = "clear, curious, no clickbait"
    language: str = "en"
    prompt_style: str = "default"


class SourceConfig(_Strict):
    """One place content comes from. `rights` is checked by Scout, not here, so the error names the source."""

    type: Literal["local_folder", "url_list", "youtube_channel"]
    name: str
    rights: Rights | None = None
    path: str | None = None
    url: str | None = None
    min_duration_s: float | None = None
    max_duration_s: float | None = None
    published_after: date | None = None
    max_new_per_run: int | None = None


class ScoutConfig(_Strict):
    max_new_jobs_per_run: int = Field(3, ge=1)
    settle_seconds: float = Field(5, ge=0)


class IngestConfig(_Strict):
    whisper_model: str = "auto"
    device: Literal["auto", "cpu", "cuda"] = "auto"
    max_source_minutes: float = Field(180, gt=0)
    min_free_gb: float = Field(2, ge=0)


class ClipConfig(_Strict):
    min_seconds: float = Field(15, gt=0)
    max_seconds: float = Field(60, gt=0, le=60)


class ClipSelectorConfig(_Strict):
    mode: Literal["llm", "local"] = "llm"
    chunk_minutes: float = Field(25, gt=0)
    snap_window_s: float = Field(2.0, ge=0)
    min_score: float = Field(0.7, ge=0, le=1)
    max_clips_per_source: int = Field(3, ge=1)


class LLMConfig(_Strict):
    # api: call the Claude API with ANTHROPIC_API_KEY.
    # claude_code: no key; each question is written to data/jobs/<id>/claude_inbox/ for Claude Code
    # (running in your Claude plan) to answer, then the stage is rerun. See README "Run with Claude Code".
    provider: Literal["api", "claude_code"] = "api"
    model: str = "claude-sonnet-5-5"
    max_tokens: int = Field(4000, gt=0)


class CaptionConfig(_Strict):
    font: str = "Montserrat ExtraBold"
    size: int = Field(72, gt=0)
    color: str = "&H00FFFFFF"
    highlight_color: str = "&H0000E5FF"
    outline: float = Field(4, ge=0)
    words_per_line: int = Field(3, ge=1, le=6)
    position_pct: float = Field(70, ge=0, le=100)


class EditorConfig(_Strict):
    reframe_mode: Literal["auto", "center"] = "auto"
    scene_threshold: float = Field(0.3, gt=0, lt=1)
    max_pause_s: float = Field(0.6, gt=0)
    trim_silences: bool = True
    target_lufs: float = -14
    true_peak_db: float = -1.5
    hook_text: bool = True
    hook_seconds: float = Field(2.5, ge=0)
    music: bool = False
    music_volume: float = Field(0.12, ge=0, le=1)
    crf: int = Field(20, ge=0, le=51)
    preset: str = "medium"
    fps: int = Field(30, gt=0)
    captions: CaptionConfig = CaptionConfig()


class MetadataConfig(_Strict):
    extra_hashtags: list[str] = []


class ReviewConfig(_Strict):
    auto_approve: bool = False
    notify: Literal["none", "discord"] = "none"
    open_player: bool = True


class ScheduleConfig(_Strict):
    timezone: str = "America/New_York"
    slots: list[str] = []

    @field_validator("slots")
    @classmethod
    def _check_slots(cls, slots: list[str]) -> list[str]:
        for slot in slots:
            parts = slot.split(":")
            if len(parts) != 2 or not all(p.isdigit() for p in parts) or not (0 <= int(parts[0]) < 24 and 0 <= int(parts[1]) < 60):
                raise ValueError(f"slot {slot!r} must look like HH:MM")
        return slots


class QuotaConfig(_Strict):
    upload_bucket_per_day: int = 100
    default_units_per_day: int = 10000
    cost_videos_insert: int = 1
    cost_thumbnail_set: int = 50


class PosterConfig(_Strict):
    privacy: Literal["private", "unlisted", "public"] = "private"
    dry_run: bool = True
    category_id: str = "22"
    made_for_kids: bool = False
    contains_synthetic_media: bool = False
    set_thumbnail: bool = False
    daily_upload_limit: int = Field(10, ge=0)
    schedule: ScheduleConfig = ScheduleConfig()
    quota: QuotaConfig = QuotaConfig()


class AnalystConfig(_Strict):
    enabled: bool = True
    min_age_days: int = Field(2, ge=0)        # YouTube Analytics numbers lag about 2 days
    max_age_days: int = Field(28, ge=1)       # stop updating a Short after this
    learn_every: int = Field(20, ge=1)        # rewrite learned_notes.md after this many newly measured Shorts
    keep_versions: int = Field(5, ge=1)       # old learned_notes.md versions kept in learned_notes_history/
    max_keyword_bonus: float = Field(0.1, ge=0, le=0.5)  # cap on the score nudge per clip, up or down


class Settings(_Strict):
    """Everything in config.yaml, plus paths and secrets resolved at load time."""

    channel: ChannelConfig = ChannelConfig()
    sources: list[SourceConfig] = []
    scout: ScoutConfig = ScoutConfig()
    ingest: IngestConfig = IngestConfig()
    clip: ClipConfig = ClipConfig()
    clip_selector: ClipSelectorConfig = ClipSelectorConfig()
    llm: LLMConfig = LLMConfig()
    editor: EditorConfig = EditorConfig()
    metadata: MetadataConfig = MetadataConfig()
    review: ReviewConfig = ReviewConfig()
    poster: PosterConfig = PosterConfig()
    analyst: AnalystConfig = AnalystConfig()

    # Filled in by load_config, not read from YAML.
    root: Path = Path(".")
    config_path: Path = Path("config/config.yaml")
    anthropic_api_key: str | None = Field(default=None, repr=False)
    discord_webhook_url: str | None = Field(default=None, repr=False)

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "shorts.db"

    @property
    def secrets_dir(self) -> Path:
        return self.root / "secrets"

    @property
    def prompts_dir(self) -> Path:
        return self.root / "config" / "prompts" / self.channel.prompt_style

    def job_dir(self, job_id: int) -> Path:
        return self.data_dir / "jobs" / str(job_id)

    def resolve(self, path: str | Path) -> Path:
        """A config path, made absolute against the repo root."""
        p = Path(path)
        return p if p.is_absolute() else self.root / p


def find_config(start: Path | None = None) -> Path:
    """config/config.yaml in the current folder or any parent."""
    here = (start or Path.cwd()).resolve()
    for folder in [here, *here.parents]:
        candidate = folder / "config" / "config.yaml"
        if candidate.exists():
            return candidate
    raise ConfigError("config/config.yaml not found in this folder or any parent.",
                      "Run shorts from inside the repo folder.")


def load_config(path: str | Path | None = None) -> Settings:
    """Load and validate settings. A bad value fails with the key and file named."""
    cfg_path = Path(path).resolve() if path else find_config()
    if not cfg_path.exists():
        raise ConfigError(f"Config file not found: {cfg_path}", "Copy config/config.yaml from the repo.")
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{cfg_path} is not valid YAML: {exc}", "Check indentation and quotes.") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{cfg_path} must be a mapping of settings at the top level.")
    root = cfg_path.parent.parent
    load_dotenv(root / ".env", override=False)
    try:
        settings = Settings(**raw, root=root, config_path=cfg_path)
    except ValidationError as exc:
        lines = []
        for err in exc.errors():
            key = ".".join(str(p) for p in err["loc"])
            lines.append(f"  {key}: {err['msg']}")
        raise ConfigError(f"Invalid settings in {cfg_path}:\n" + "\n".join(lines),
                          "Fix the keys above; README 'Config reference' lists every key.") from exc
    settings.anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY") or None
    settings.discord_webhook_url = os.environ.get("DISCORD_WEBHOOK_URL") or None
    return settings
