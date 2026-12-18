"""Thin Claude client: prompt file + variables + pydantic schema -> validated data.

Prompts live in config/prompts/<style>/<name>.md and use {{variable}} placeholders.
Responses are cached per job, keyed by a hash of model + prompt + variables, so reruns cost nothing.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, TypeVar

from pydantic import TypeAdapter, ValidationError
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from shorts.core import db
from shorts.core.config import Settings
from shorts.core.errors import ClaudeAnswerNeeded, StageError
from shorts.core.logging import get_logger

log = get_logger("llm")
T = TypeVar("T")

SYSTEM = ("You are a careful assistant inside a video-editing pipeline. Reply with JSON only: no prose, no code fences. "
          "Use only facts present in the input; never invent quotes, numbers or claims.")
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def extract_json(text: str) -> Any:
    """The first JSON object or array in `text`, even inside code fences or surrounded by prose."""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    candidates.append(text)
    decoder = json.JSONDecoder()
    for candidate in candidates:
        for i, ch in enumerate(candidate):
            if ch not in "[{":
                continue
            try:
                value, _ = decoder.raw_decode(candidate[i:])
                return value
            except json.JSONDecodeError:
                continue
    raise ValueError("no JSON object or array found in the model reply")


def render_prompt(template: str, variables: dict[str, Any]) -> str:
    """Replace {{name}} placeholders. Non-string values are JSON-encoded. Unknown placeholders are an error."""
    def sub(match: re.Match) -> str:
        key = match.group(1)
        if key not in variables:
            raise KeyError(f"prompt variable {key!r} was not provided")
        value = variables[key]
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
    return re.sub(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}", sub, template)


def _retryable(exc: BaseException) -> bool:
    """Retry 429, 5xx and connection errors; never other 4xx."""
    import anthropic
    if isinstance(exc, (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError)):
        return True
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code >= 500
    return False


class LLMClient:
    """Calls Claude for JSON answers, with caching, validation retry and usage logging."""

    def __init__(self, settings: Settings, conn: sqlite3.Connection | None = None,
                 send: Callable[[str, str], tuple[str, int, int]] | None = None) -> None:
        """`send(system, user) -> (text, input_tokens, output_tokens)` can be injected for tests."""
        self.settings = settings
        self.conn = conn
        self._send = send
        self._client = None

    # -- transport ----------------------------------------------------------
    def _anthropic_send(self, system: str, user: str) -> tuple[str, int, int]:
        import anthropic
        if self._client is None:
            if not self.settings.anthropic_api_key:
                raise StageError("llm", None, "ANTHROPIC_API_KEY is not set.",
                                 "Add it to .env (see README step 3), or set clip_selector.mode: local.")
            # tenacity does the retrying, so the SDK's own retries are off.
            self._client = anthropic.Anthropic(api_key=self.settings.anthropic_api_key, max_retries=0)

        @retry(retry=retry_if_exception(_retryable), stop=stop_after_attempt(3),
               wait=wait_exponential(multiplier=2, min=2, max=30), reraise=True)
        def call():
            return self._client.beta.messages.create(
                model=self.settings.llm.model,
                max_tokens=self.settings.llm.max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )

        try:
            response = call()
        except anthropic.APIStatusError as exc:
            raise StageError("llm", None, f"Claude API error {exc.status_code}: {exc.message}",
                             "Check ANTHROPIC_API_KEY, the model name in llm.model, and your account limits.") from exc
        except anthropic.APIConnectionError as exc:
            raise StageError("llm", None, f"Could not reach the Claude API: {exc}", "Check your internet connection.") from exc
        if response.stop_reason == "refusal":
            raise StageError("llm", None, "Claude declined this request.", "Try another clip or set clip_selector.mode: local.")
        text = "".join(block.text for block in response.content if getattr(block, "type", "") == "text")
        return text, int(response.usage.input_tokens or 0), int(response.usage.output_tokens or 0)

    def send(self, system: str, user: str) -> tuple[str, int, int]:
        return (self._send or self._anthropic_send)(system, user)

    # -- public API ---------------------------------------------------------
    def call_json(self, prompt_name: str, variables: dict[str, Any], schema: type[T] | Any,
                  job_id: int | None = None, cache_dir: Path | None = None) -> T:
        """Fill the prompt, call Claude, and return the reply validated against `schema` (a pydantic type)."""
        path = self.settings.prompts_dir / f"{prompt_name}.md"
        if not path.exists():
            raise StageError("llm", job_id, f"Prompt file missing: {path}", "Check channel.prompt_style in config.yaml.")
        user = render_prompt(path.read_text(encoding="utf-8"), variables)
        adapter = TypeAdapter(schema)
        key = hashlib.sha256(json.dumps([self.settings.llm.model, SYSTEM, user], ensure_ascii=False).encode()).hexdigest()[:24]
        folder = cache_dir or (self.settings.job_dir(job_id) / "llm_cache" if job_id is not None else self.settings.data_dir / "llm_cache")
        cache_file = folder / f"{prompt_name}-{key}.json"
        if cache_file.exists():
            try:
                data = adapter.validate_python(json.loads(cache_file.read_text(encoding="utf-8")))
                self._usage(job_id, prompt_name, 0, 0, cached=True)
                log.debug("llm cache hit for %s", cache_file.name)
                return data
            except (ValidationError, json.JSONDecodeError):
                cache_file.unlink()

        if self.settings.llm.provider == "claude_code" and self._send is None:
            self._ask_claude_code(prompt_name, user, cache_file, schema, job_id)

        message = user
        last_error = ""
        for attempt in range(2):
            text, tin, tout = self.send(SYSTEM, message)
            self._usage(job_id, prompt_name, tin, tout, cached=False)
            try:
                raw = extract_json(text)
                data = adapter.validate_python(raw)
            except (ValueError, ValidationError) as exc:
                last_error = str(exc)
                log.warning("%s: reply failed validation (attempt %d): %s", prompt_name, attempt + 1, last_error[:300])
                message = (f"{user}\n\nYour previous reply was invalid:\n{last_error[:2000]}\n"
                           "Reply again with JSON only that matches the required schema exactly.")
                continue
            folder.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
            return data
        raise StageError("llm", job_id, f"Claude's reply to '{prompt_name}' did not match the expected format: {last_error[:500]}",
                         "Rerun the stage; if it keeps failing, check the prompt file or use clip_selector.mode: local.")

    def _ask_claude_code(self, prompt_name: str, user: str, answer_file: Path, schema: Any, job_id: int | None) -> None:
        """Write the question to claude_inbox/ and stop the stage until the answer file exists."""
        inbox = answer_file.parent.parent / "claude_inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        answer_file.parent.mkdir(parents=True, exist_ok=True)
        question = inbox / f"{answer_file.stem}.md"
        try:
            json_schema = json.dumps(TypeAdapter(schema).json_schema(), indent=1)
        except Exception:  # noqa: BLE001 - the schema is a hint only
            json_schema = "(see the prompt)"
        question.write_text(
            f"# Question for Claude: {prompt_name}\n\n"
            f"Write your answer as JSON only to:\n`{answer_file}`\n\n"
            f"## System\n{SYSTEM}\n\n## JSON schema\n```json\n{json_schema}\n```\n\n## Prompt\n{user}\n",
            encoding="utf-8")
        log.info("waiting for Claude Code to answer %s", question)
        raise ClaudeAnswerNeeded("llm", job_id, f"Question '{prompt_name}' is waiting for Claude Code: {question}",
                                 f"Answer it by writing JSON to {answer_file}, then rerun this stage.")

    def _usage(self, job_id: int | None, prompt: str, tin: int, tout: int, cached: bool) -> None:
        if self.conn is not None:
            db.record_llm_usage(self.conn, job_id, prompt, self.settings.llm.model, tin, tout, cached)
