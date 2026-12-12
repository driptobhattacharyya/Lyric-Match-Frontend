"""Settings from environment variables (with overrides for tests)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent

DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_OPENAI_MODEL = "gpt-6-luna"
#: Every LLM provider the app knows, in the default try order.
KNOWN_LLM_PROVIDERS = ("deepseek", "gemini", "openai")
DEFAULT_LLM_PROVIDERS = ",".join(KNOWN_LLM_PROVIDERS)
DEFAULT_ALLOWED_ORIGINS = "http://localhost:5173"
DEFAULT_SNIPPET_CACHE_PATH = BACKEND_DIR / "data" / "snippets.json"
DEFAULT_CATALOG_DIR = BACKEND_DIR / "lyric_match" / "catalog"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"

log = logging.getLogger(__name__)


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer") from None


def _float(name: str, default: float) -> float:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    try:
        return float(value)
    except ValueError:
        raise RuntimeError(f"{name} must be a number") from None


def parse_llm_providers(value: str | None) -> list[str]:
    """LLM_PROVIDERS: comma-separated, tried in order; empty means the default order.

    Unknown names (e.g. a provider that was removed) are logged and skipped; if none
    is left, the default order is used.
    """
    names: list[str] = []
    unknown: list[str] = []
    for raw in (value or "").split(","):
        name = raw.strip().lower()
        if not name or name in names or name in unknown:
            continue
        (names if name in KNOWN_LLM_PROVIDERS else unknown).append(name)
    if unknown:
        log.warning(
            "LLM_PROVIDERS has unknown provider(s) %s, skipped; choose from %s",
            ",".join(unknown),
            ",".join(KNOWN_LLM_PROVIDERS),
        )
    if not names:
        return list(KNOWN_LLM_PROVIDERS)
    return names


def load_settings(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    env = os.environ.get
    settings: dict[str, Any] = {
        "SECRET_KEY": env("SECRET_KEY") or None,
        "IS_PRODUCTION": bool(env("RENDER")) or env("APP_ENV", "").lower() == "production",
        "LLM_PROVIDERS": parse_llm_providers(env("LLM_PROVIDERS")),
        "DEEPSEEK_API_KEY": env("DEEPSEEK_API_KEY") or None,
        # No default model: DeepSeek stays off until DEEPSEEK_MODEL is set.
        "DEEPSEEK_MODEL": (env("DEEPSEEK_MODEL") or "").strip() or None,
        "DEEPSEEK_TIMEOUT_SECONDS": _float("DEEPSEEK_TIMEOUT_SECONDS", 15.0),
        "DEEPSEEK_BASE_URL": (env("DEEPSEEK_BASE_URL") or "").strip().rstrip("/")
        or DEFAULT_DEEPSEEK_BASE_URL,
        "GEMINI_API_KEY": env("GEMINI_API_KEY") or None,
        "GEMINI_MODEL": env("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL,
        "GEMINI_TIMEOUT_SECONDS": _float("GEMINI_TIMEOUT_SECONDS", 12.0),
        "OPENAI_API_KEY": env("OPENAI_API_KEY") or None,
        "OPENAI_MODEL": env("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL,
        "OPENAI_TIMEOUT_SECONDS": _float("OPENAI_TIMEOUT_SECONDS", 12.0),
        # "low" suits reasoning models (GPT-5 family); set empty for models without reasoning.
        "OPENAI_REASONING_EFFORT": env("OPENAI_REASONING_EFFORT", "low").strip() or None,
        "FAKE_LLM": _bool("FAKE_LLM", False),
        "SUPABASE_URL": (env("SUPABASE_URL") or "").strip() or None,
        "SUPABASE_SERVICE_ROLE_KEY": env("SUPABASE_SERVICE_ROLE_KEY") or None,
        "SUPABASE_TIMEOUT_SECONDS": _float("SUPABASE_TIMEOUT_SECONDS", 3.0),
        # 1 = in-memory leaderboard, no Supabase (local e2e). Snippets stay in memory.
        "FAKE_DB": _bool("FAKE_DB", False),
        "CATALOG_DIR": env("CATALOG_DIR") or str(DEFAULT_CATALOG_DIR),
        "ROUNDS_PER_GAME": 8,
        "ROUND_SECONDS": {"type": 45, "choice": 20},
        "RECEIPT_MAX_AGE_SECONDS": 60 * 60,
        "ALLOWED_ORIGINS": [
            o.strip().rstrip("/")
            for o in (env("ALLOWED_ORIGINS") or DEFAULT_ALLOWED_ORIGINS).split(",")
            if o.strip()
        ],
        # Shared with the frontend Worker proxy; when it matches, X-Proxy-Client-IP is
        # trusted as the client IP for rate limiting. Unset: that header is ignored.
        "PROXY_SHARED_SECRET": (env("PROXY_SHARED_SECRET") or "").strip() or None,
        "MAX_LLM_CALLS_PER_DAY": _int("MAX_LLM_CALLS_PER_DAY", 200),
        "SNIPPET_CACHE_PATH": env("SNIPPET_CACHE_PATH") or str(DEFAULT_SNIPPET_CACHE_PATH),
        "CACHE_HIT_PROBABILITY": _float("CACHE_HIT_PROBABILITY", 0.85),
        "MAX_VARIANTS_PER_SONG": 3,
        "TOKEN_TTL_SECONDS": 15 * 60,
        "RATELIMIT_ENABLED": _bool("RATELIMIT_ENABLED", True),
        "RATE_LIMIT_ROUNDS": env("RATE_LIMIT_ROUNDS") or "20 per minute;300 per day",
        "RATE_LIMIT_ACTIONS": env("RATE_LIMIT_ACTIONS") or "60 per minute",
        "RATE_LIMIT_SCORES": env("RATE_LIMIT_SCORES") or "6 per minute;60 per day",
        "RATE_LIMIT_READS": env("RATE_LIMIT_READS") or "60 per minute",
        "MAX_CONTENT_LENGTH": 16 * 1024,
        # Test hooks: a generator (or list of them) instead of the LLM providers/Fake,
        # an httpx2 transport for PostgREST, and ready-made stores.
        "SNIPPET_GENERATOR": None,
        "SUPABASE_TRANSPORT": None,
        "LEADERBOARD_STORE": None,
        "SNIPPET_STORE": None,
    }
    settings.update(overrides or {})
    if isinstance(settings["LLM_PROVIDERS"], str):
        settings["LLM_PROVIDERS"] = parse_llm_providers(settings["LLM_PROVIDERS"])
    return settings
