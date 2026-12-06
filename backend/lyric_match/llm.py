"""Lyric snippet generators: Gemini (primary), OpenAI (fallback), and a
deterministic fake for dev/e2e.

Only catalogue data (title, artist, film) ever goes into a prompt, never user
input. Keys are never logged.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Protocol

from .latin import is_latin_text
from .songs import Song

log = logging.getLogger(__name__)

MAX_SNIPPET_CHARS = 500
MIN_SNIPPET_LINES = 2
MAX_SNIPPET_LINES = 4
#: Upper bound on generated tokens (a snippet is well under 200; headroom for thinking).
MAX_OUTPUT_TOKENS = 1024

PROMPT_TEMPLATE = (
    'Quote 2 to 4 consecutive lines from the lyrics of the song "{title}" by {artist}{film}. '
    "Pick a recognisable passage that a fan could identify the song from. "
    "If possible, choose lines that do not contain the song title itself. "
    "{script}"
    'Respond with JSON of the form {{"lyrics": "<lines separated by \\n>"}}.'
)
SCRIPT_INSTRUCTIONS = {
    "en": "Write the lines in Latin script. ",
    "hi": (
        "The song is in Hindi: write the lines in romanised Hindi (Latin script, the way "
        "Hindi lyrics are commonly typed in English letters). Never use Devanagari. "
    ),
}
SNIPPET_SCHEMA = {
    "type": "object",
    "properties": {"lyrics": {"type": "string"}},
    "required": ["lyrics"],
    "additionalProperties": False,
}


def build_prompt(song: Song) -> str:
    film = f' from the film "{song.film}"' if song.film else ""
    script = SCRIPT_INSTRUCTIONS.get(song.language, SCRIPT_INSTRUCTIONS["en"])
    return PROMPT_TEMPLATE.format(title=song.title, artist=song.artist, film=film, script=script)


class GenerationError(Exception):
    """A provider call failed (network, timeout, HTTP error). Carries only safe
    metadata (never the provider's message, which can echo request details)."""

    def __init__(
        self,
        provider: str,
        error: str,
        status: int | None = None,
        retry_after: float | None = None,
        daily_quota: bool = False,
    ):
        super().__init__(f"{provider}: {error} status={status}")
        self.provider = provider
        self.error = error
        self.status = status
        self.retry_after = retry_after
        self.daily_quota = daily_quota


def _retry_after(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        value = float(headers.get("retry-after", ""))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def classify_error(provider: str, exc: Exception) -> GenerationError:
    """Map an SDK exception to a GenerationError (status, Retry-After, daily quota)."""
    status = getattr(exc, "status_code", None)
    if status is None and isinstance(getattr(exc, "code", None), int):
        status = exc.code  # google.genai.errors.APIError
    text = " ".join(
        str(x) for x in (getattr(exc, "code", ""), getattr(exc, "status", ""), exc) if x
    ).lower()
    daily = status == 429 and (
        "insufficient_quota" in text or "perday" in text or "per_day" in text or "daily" in text
    )
    return GenerationError(
        provider,
        type(exc).__name__,
        status=status if isinstance(status, int) else None,
        retry_after=_retry_after(exc),
        daily_quota=daily,
    )


class SnippetGenerator(Protocol):
    #: Whether calls spend real API quota (and so count against the daily budget).
    uses_quota: bool

    @property
    def available(self) -> bool: ...

    def generate(self, song: Song, timeout: float | None = None) -> str | None:
        """Return a snippet, or None if the model produced nothing usable.

        Raises GenerationError when the call itself failed. ``timeout`` (seconds)
        caps this one call; no SDK-level retries happen inside it."""


def clean_snippet(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if len(lines) < MIN_SNIPPET_LINES:
        # The contract promises two to four lines; one line is a failed generation.
        return None
    snippet = "\n".join(lines[:MAX_SNIPPET_LINES])
    if len(snippet) > MAX_SNIPPET_CHARS or not is_latin_text(snippet):
        # Devanagari (or any non-Latin script) counts as a failed generation.
        return None
    return snippet


def parse_snippet_json(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return clean_snippet(data.get("lyrics")) if isinstance(data, dict) else None


class FakeGenerator:
    """Placeholder text only; never real lyrics. Enabled with FAKE_LLM=1."""

    name = "fake"
    uses_quota = False
    available = True

    def generate(self, song: Song, timeout: float | None = None) -> str | None:
        return "\n".join(f"♪ placeholder lyric line {n} for {song.id} ♪" for n in (1, 2))


class GeminiGenerator:
    name = "gemini"
    uses_quota = True

    def __init__(
        self,
        api_key: str | None,
        model: str,
        timeout_seconds: float,
        thinking_level: str | None = None,
    ):
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_seconds
        self._timeout_ms = int(timeout_seconds * 1000)
        self._thinking_level = thinking_level or None
        self._client = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    def _get_client(self):
        # Imported and constructed lazily so the app boots without a key.
        with self._lock:
            if self._client is None:
                from google import genai
                from google.genai import types

                self._client = genai.Client(
                    api_key=self._api_key,
                    http_options=types.HttpOptions(timeout=self._timeout_ms),
                )
            return self._client

    def build_config(self, timeout: float | None = None):
        from google.genai import types

        extra = {}
        if self._thinking_level:
            extra["thinking_config"] = types.ThinkingConfig(thinking_level=self._thinking_level)
        return types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=types.Schema(
                type=types.Type.OBJECT,
                properties={"lyrics": types.Schema(type=types.Type.STRING)},
                required=["lyrics"],
            ),
            temperature=0.9,
            max_output_tokens=MAX_OUTPUT_TOKENS,
            # One budget unit must be one HTTP request: no continuation loop, no tools.
            automatic_continuation=False,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            # Per-call timeout (milliseconds); the client has no retry options set.
            http_options=types.HttpOptions(timeout=int((timeout or self._timeout) * 1000)),
            **extra,
        )

    def generate(self, song: Song, timeout: float | None = None) -> str | None:
        if not self.available:
            return None
        config = self.build_config(timeout)
        prompt = build_prompt(song)
        try:
            response = self._get_client().models.generate_content(
                model=self._model, contents=prompt, config=config
            )
            text = response.text
        except Exception as exc:  # network, quota, safety, SDK errors
            err = classify_error(self.name, exc)
            log.warning(
                "llm_call_failed provider=gemini song_id=%s error=%s status=%s",
                song.id,
                err.error,
                err.status,
            )
            raise err from None
        if text is None:
            log.warning(
                "llm_empty_response provider=gemini song_id=%s finish_reason=%s",
                song.id,
                _finish_reason(response),
            )
            return None
        snippet = parse_snippet_json(text)
        if snippet is None:
            log.warning(
                "llm_unusable_response provider=gemini song_id=%s finish_reason=%s",
                song.id,
                _finish_reason(response),
            )
        return snippet


def _finish_reason(response: object) -> str | None:
    try:
        reason = response.candidates[0].finish_reason  # type: ignore[attr-defined]
    except (AttributeError, IndexError, TypeError):
        return None
    return getattr(reason, "name", None) or (str(reason) if reason is not None else None)


class OpenAIGenerator:
    """Fallback provider: OpenAI Responses API with JSON-schema structured output."""

    name = "openai"
    uses_quota = True

    def __init__(
        self,
        api_key: str | None,
        model: str,
        timeout_seconds: float,
        reasoning_effort: str | None = None,
    ):
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_seconds
        self._reasoning_effort = reasoning_effort or None
        self._client = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    def _get_client(self):
        with self._lock:
            if self._client is None:
                from openai import OpenAI

                # No SDK retries: a retry (or a Retry-After sleep of up to 120 s)
                # inside a request would blow the round deadline.
                self._client = OpenAI(api_key=self._api_key, timeout=self._timeout, max_retries=0)
            return self._client

    def generate(self, song: Song, timeout: float | None = None) -> str | None:
        if not self.available:
            return None
        kwargs: dict = {
            "timeout": timeout or self._timeout,
            "model": self._model,
            "input": build_prompt(song),
            "store": False,
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "lyric_snippet",
                    "strict": True,
                    "schema": SNIPPET_SCHEMA,
                }
            },
        }
        if self._reasoning_effort:
            kwargs["reasoning"] = {"effort": self._reasoning_effort}
        try:
            response = self._get_client().responses.create(**kwargs)
            text = getattr(response, "output_text", None)
        except Exception as exc:  # network, quota, refusal, SDK errors
            err = classify_error(self.name, exc)
            log.warning(
                "llm_call_failed provider=openai song_id=%s error=%s status=%s",
                song.id,
                err.error,
                err.status,
            )
            raise err from None
        snippet = parse_snippet_json(text)
        if snippet is None:
            log.warning("llm_unusable_response provider=openai song_id=%s", song.id)
        return snippet
