"""Lyric snippet generators (DeepSeek, Gemini, OpenAI), the refusal filter, and a
deterministic fake for dev/e2e.

The provider order comes from LLM_PROVIDERS (default deepseek,gemini,openai).

Only catalogue data (title, artist, film) ever goes into a prompt, never user
input. Keys are never logged.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any, Protocol

from .config import DEFAULT_DEEPSEEK_BASE_URL
from .latin import is_latin_text
from .songs import Song

log = logging.getLogger(__name__)

MAX_SNIPPET_CHARS = 500
MAX_SNIPPET_LINES = 4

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


_KEY_LIKE = re.compile(r"\b(?:sk|gsk|key)[-_][A-Za-z0-9_-]{6,}")


def error_detail(exc: BaseException) -> str:
    """A short, single-line reason from an API error, for the logs.

    OpenAI-compatible SDK errors carry the provider's JSON error body; its
    ``message`` (e.g. an unknown model or an unsupported parameter) is what
    explains a 400. The exception's own text is never used (it can echo request
    details), and anything shaped like an API key is masked.
    """
    body = getattr(exc, "body", None)
    message = None
    if isinstance(body, dict):
        inner = body.get("error", body)
        if isinstance(inner, dict):
            message = inner.get("message")
    if not message:
        return ""
    text = " ".join(str(message).split())
    return _KEY_LIKE.sub("[redacted]", text)[:300]


def build_prompt(song: Song) -> str:
    film = f' from the film "{song.film}"' if song.film else ""
    script = SCRIPT_INSTRUCTIONS.get(song.language, SCRIPT_INSTRUCTIONS["en"])
    return PROMPT_TEMPLATE.format(title=song.title, artist=song.artist, film=film, script=script)


class SnippetGenerator(Protocol):
    name: str
    #: Whether calls spend real API quota (and so count against the daily budget).
    uses_quota: bool

    @property
    def available(self) -> bool: ...

    def generate(self, song: Song) -> str | None:
        """Return a snippet, or None if the model produced nothing usable."""


def clean_snippet(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines:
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


# Phrases an assistant uses when it declines or talks about the request instead of
# answering it. Each is specific enough not to match ordinary lyric lines (a line
# may start with "Sorry" or contain "can't" and still be a lyric).
_REFUSAL_PATTERNS = [
    re.compile(p)
    for p in (
        r"\bi(?: can't| cannot| can not| am unable to|'m unable to| am not able to"
        r"|'m not able to) (?:provide|reproduce|quote|share)\b",
        r"\bcan(?:'t|not) share (?:the |these |those |its |any |full |complete )*"
        r"(?:lyrics|lines|passage|text|song)\b",
        r"\bcopyrighted\b",
        r"\bi'?m sorry,? but i(?: can't| cannot| am unable to|'m unable to| am not able to)"
        r" (?:provide|share|quote|reproduce|help with|assist with|comply)\b",
        r"\bas an ai\b",
        r"\bsummari[sz]e (?:the|this|that) (?:passage|song|lyrics)\b",
        r"\bi can help (?:you )?identify\b",
        r"\blyrics (?:are|is) (?:protected|copyrighted|under copyright)\b",
        r"\bquoted lyrics\b",
    )
]
_LYRICS_TALK = re.compile(r"\b(?:lyrics?|quot(?:e|ed|es|ing))\b")


def looks_like_refusal(text: str, title: str | None = None) -> bool:
    """True when ``text`` reads as an assistant refusal or meta-text, not lyrics.

    Conservative on purpose: besides the refusal phrases above, a line is only
    rejected for naming the song's own ``title`` when that same line also talks
    about lyrics or quoting.
    """
    normalized = text.lower().replace("\u2019", "'").replace("\u2018", "'")
    lines = normalized.splitlines()
    if any(p.search(line) for line in lines for p in _REFUSAL_PATTERNS):
        return True
    needle = (title or "").strip().lower()
    if needle:
        title_re = re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")
        for line in lines:
            if title_re.search(line) and _LYRICS_TALK.search(line):
                return True
    return False


def accept_snippet(raw: object, song: Song, provider: str) -> str | None:
    """Clean a generator's output; None (logged) if unusable or a refusal."""
    text = clean_snippet(raw)
    if text and looks_like_refusal(text, song.title):
        log.warning("llm_refusal provider=%s song_id=%s", provider, song.id)
        return None
    return text


class FakeGenerator:
    """Placeholder text only; never real lyrics. Enabled with FAKE_LLM=1."""

    name = "fake"
    uses_quota = False
    available = True

    def generate(self, song: Song) -> str | None:
        return "\n".join(f"♪ placeholder lyric line {n} for {song.id} ♪" for n in (1, 2))


class GeminiGenerator:
    name = "gemini"
    uses_quota = True

    def __init__(self, api_key: str | None, model: str, timeout_seconds: float):
        self._api_key = api_key
        self._model = model
        self._timeout_ms = int(timeout_seconds * 1000)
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

    def generate(self, song: Song) -> str | None:
        if not self.available:
            return None
        from google.genai import types

        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=types.Schema(
                type=types.Type.OBJECT,
                properties={"lyrics": types.Schema(type=types.Type.STRING)},
                required=["lyrics"],
            ),
            temperature=0.9,
            # No tools are declared; make sure the SDK never loops on our quota.
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        prompt = build_prompt(song)
        try:
            response = self._get_client().models.generate_content(
                model=self._model, contents=prompt, config=config
            )
            text = response.text
        except Exception as exc:  # network, quota, safety, SDK errors: all "no snippet"
            log.warning(
                "llm_call_failed provider=gemini song_id=%s error=%s status=%s",
                song.id,
                type(exc).__name__,
                getattr(exc, "code", None),
            )
            return None
        if text is None:
            log.warning("llm_empty_response provider=gemini song_id=%s", song.id)
            return None
        snippet = parse_snippet_json(text)
        if snippet is None:
            log.warning("llm_unusable_response provider=gemini song_id=%s", song.id)
        return snippet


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

                self._client = OpenAI(api_key=self._api_key, timeout=self._timeout, max_retries=1)
            return self._client

    def generate(self, song: Song) -> str | None:
        if not self.available:
            return None
        kwargs: dict = {
            "model": self._model,
            "input": build_prompt(song),
            "store": False,
            "max_output_tokens": 2000,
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
        except Exception as exc:  # network, quota, refusal, SDK errors: all "no snippet"
            log.warning(
                "llm_call_failed provider=openai song_id=%s error=%s status=%s detail=%r",
                song.id,
                type(exc).__name__,
                getattr(exc, "status_code", None),
                error_detail(exc),
            )
            return None
        snippet = parse_snippet_json(text)
        if snippet is None:
            log.warning("llm_unusable_response provider=openai song_id=%s", song.id)
        return snippet


class DeepSeekGenerator:
    """DeepSeek's OpenAI-compatible Chat Completions API, with JSON-object output."""

    name = "deepseek"
    uses_quota = True

    def __init__(
        self,
        api_key: str | None,
        model: str | None,
        timeout_seconds: float,
        base_url: str | None = None,
    ):
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_seconds
        self._base_url = base_url or DEFAULT_DEEPSEEK_BASE_URL
        self._client = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        # No default model: without DEEPSEEK_MODEL the provider stays off.
        return bool(self._api_key and self._model)

    def _get_client(self):
        with self._lock:
            if self._client is None:
                from openai import OpenAI

                self._client = OpenAI(
                    api_key=self._api_key,
                    base_url=self._base_url,
                    timeout=self._timeout,
                    max_retries=1,
                )
            return self._client

    def generate(self, song: Song) -> str | None:
        if not self.available:
            return None
        try:
            # JSON mode requires the word "JSON" in the prompt; build_prompt has it.
            response = self._get_client().chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": build_prompt(song)}],
                response_format={"type": "json_object"},
                temperature=0.9,
                max_tokens=2000,
            )
            # Only the answer: reasoning models put their thinking in a separate
            # reasoning_content field, which is never used.
            text = response.choices[0].message.content if response.choices else None
        except Exception as exc:  # network, quota, SDK errors: all "no snippet"
            log.warning(
                "llm_call_failed provider=deepseek song_id=%s error=%s status=%s detail=%r",
                song.id,
                type(exc).__name__,
                getattr(exc, "status_code", None),
                error_detail(exc),
            )
            return None
        if not text or not text.strip():
            log.warning("llm_empty_response provider=deepseek song_id=%s", song.id)
            return None
        snippet = parse_snippet_json(text)
        if snippet is None:
            log.warning("llm_unusable_response provider=deepseek song_id=%s", song.id)
        return snippet


def build_generators(settings: dict[str, Any]) -> list[SnippetGenerator]:
    """Real providers in LLM_PROVIDERS order (unavailable ones included)."""
    if settings.get("DEEPSEEK_API_KEY") and not settings.get("DEEPSEEK_MODEL"):
        log.warning(
            "DEEPSEEK_API_KEY is set but DEEPSEEK_MODEL is not: the DeepSeek provider is off"
        )
    factories = {
        "deepseek": lambda: DeepSeekGenerator(
            api_key=settings.get("DEEPSEEK_API_KEY"),
            model=settings.get("DEEPSEEK_MODEL"),
            timeout_seconds=settings["DEEPSEEK_TIMEOUT_SECONDS"],
            base_url=settings.get("DEEPSEEK_BASE_URL"),
        ),
        "gemini": lambda: GeminiGenerator(
            api_key=settings["GEMINI_API_KEY"],
            model=settings["GEMINI_MODEL"],
            timeout_seconds=settings["GEMINI_TIMEOUT_SECONDS"],
        ),
        "openai": lambda: OpenAIGenerator(
            api_key=settings["OPENAI_API_KEY"],
            model=settings["OPENAI_MODEL"],
            timeout_seconds=settings["OPENAI_TIMEOUT_SECONDS"],
            reasoning_effort=settings["OPENAI_REASONING_EFFORT"],
        ),
    }
    return [factories[name]() for name in settings["LLM_PROVIDERS"] if name in factories]
