"""Lyric Match API: guess the song from a short lyric snippet."""

from __future__ import annotations

import ipaddress
import logging
import secrets
import time
from typing import Any

from dotenv import load_dotenv
from flask import Flask, request
from flask_cors import CORS
from flask_limiter import Limiter
from werkzeug.middleware.proxy_fix import ProxyFix

from .api import create_blueprint
from .config import DEFAULT_ALLOWED_ORIGINS, load_settings
from .errors import register_error_handlers
from .games import GameService, MemoryGameStore, Rules
from .keys import derive_key
from .leaderboard import MemoryLeaderboard
from .llm import FakeGenerator, GeminiGenerator, OpenAIGenerator
from .snippets import DailyBudget, SnippetCache, SnippetService, load_cache_file
from .songs import Catalogue
from .state import AppState
from .supabase import (
    PersistentBudget,
    PostgrestClient,
    SupabaseGameStore,
    SupabaseLeaderboard,
    SupabaseSnippetStore,
)

log = logging.getLogger("lyric_match")


def _configure_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s level=%(levelname)s logger=%(name)s %(message)s",
        )
    # Per-request INFO lines from HTTP clients are noise (and include URLs).
    for name in ("httpx2", "httpx", "httpcore2", "httpcore", "openai", "google_genai"):
        logging.getLogger(name).setLevel(logging.WARNING)


def _secret_key(settings: dict[str, Any]) -> str:
    if settings["SECRET_KEY"]:
        return settings["SECRET_KEY"]
    if settings["IS_PRODUCTION"]:
        raise RuntimeError("SECRET_KEY must be set in production")
    log.warning(
        "SECRET_KEY not set; using a random per-process key. Song ids will change "
        "on restart. Set SECRET_KEY outside local dev."
    )
    return secrets.token_urlsafe(32)


def _build_generators(settings: dict[str, Any]) -> list:
    injected = settings["SNIPPET_GENERATOR"]
    if injected is not None:
        return list(injected) if isinstance(injected, (list, tuple)) else [injected]
    if settings["FAKE_LLM"]:
        log.warning("FAKE_LLM is on: serving placeholder lyrics, no LLM is called")
        return [FakeGenerator()]
    generators = [
        GeminiGenerator(
            api_key=settings["GEMINI_API_KEY"],
            model=settings["GEMINI_MODEL"],
            timeout_seconds=settings["GEMINI_TIMEOUT_SECONDS"],
            thinking_level=settings["GEMINI_THINKING_LEVEL"],
        ),
        OpenAIGenerator(
            api_key=settings["OPENAI_API_KEY"],
            model=settings["OPENAI_MODEL"],
            timeout_seconds=settings["OPENAI_TIMEOUT_SECONDS"],
            reasoning_effort=settings["OPENAI_REASONING_EFFORT"],
        ),
    ]
    if not any(g.available for g in generators):
        log.warning("No GEMINI_API_KEY or OPENAI_API_KEY: rounds will be served from cache only")
    return generators


def _postgrest(settings: dict[str, Any]) -> PostgrestClient | None:
    if settings["FAKE_DB"]:
        return None
    url, key = settings["SUPABASE_URL"], settings["SUPABASE_SERVICE_ROLE_KEY"]
    if not url or not key:
        return None
    return PostgrestClient(
        url,
        key,
        timeout_seconds=settings["SUPABASE_TIMEOUT_SECONDS"],
        transport=settings["SUPABASE_TRANSPORT"],
    )


def _build_snippets(settings: dict[str, Any], db: PostgrestClient | None) -> SnippetService:
    generators = _build_generators(settings)
    initial: dict[str, list[str]] = {}
    store = settings["SNIPPET_STORE"]
    if not settings["FAKE_LLM"]:
        initial = load_cache_file(settings["SNIPPET_CACHE_PATH"])
        if store is None and db is not None:
            store = SupabaseSnippetStore(db)
    limit = settings["MAX_LLM_CALLS_PER_DAY"]
    if db is not None and any(g.uses_quota and g.available for g in generators):
        budget = PersistentBudget(db, limit)
    else:
        if any(g.uses_quota and g.available for g in generators):
            log.warning(
                "llm_budget_in_memory: without Supabase MAX_LLM_CALLS_PER_DAY is counted per "
                "process and resets on restart; set provider-side spend caps"
            )
        budget = DailyBudget(limit)
    return SnippetService(
        generators=generators,
        cache=SnippetCache(settings["MAX_VARIANTS_PER_SONG"], initial),
        budget=budget,
        cache_hit_probability=settings["CACHE_HIT_PROBABILITY"],
        store=store,
        deadline_seconds=settings["ROUND_DEADLINE_SECONDS"],
        call_timeout_seconds=max(
            settings["GEMINI_TIMEOUT_SECONDS"], settings["OPENAI_TIMEOUT_SECONDS"]
        ),
    )


def _build_leaderboard(settings: dict[str, Any], db: PostgrestClient | None):
    if settings["LEADERBOARD_STORE"] is not None:
        return settings["LEADERBOARD_STORE"]
    if settings["FAKE_DB"]:
        log.warning("FAKE_DB is on: leaderboard is in memory and resets on restart")
        return MemoryLeaderboard()
    return SupabaseLeaderboard(db) if db is not None else None


def _build_games(settings: dict[str, Any], db: PostgrestClient | None) -> GameService:
    clock = settings["CLOCK"] or time.time
    rules = Rules(
        rounds_per_game=int(settings["ROUNDS_PER_GAME"]),
        hearts=int(settings["HEARTS"]),
        max_attempts=dict(settings["MAX_ATTEMPTS"]),
        round_seconds=dict(settings["ROUND_SECONDS"]),
        grace_seconds=float(settings["GUESS_GRACE_SECONDS"]),
        max_age_seconds=float(settings["GAME_MAX_AGE_SECONDS"]),
    )
    store = settings["GAME_STATE_STORE"]
    if store is None and settings["GAME_STORE"] == "supabase":
        if db is None:
            raise RuntimeError(
                "GAME_STORE=supabase needs SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY"
            )
        store = SupabaseGameStore(db, rules.max_age_seconds, clock=clock)
    elif store is None:
        if settings["GAME_STORE"] not in ("memory", ""):
            raise RuntimeError('GAME_STORE must be "memory" or "supabase"')
        store = MemoryGameStore(rules.max_age_seconds, settings["MAX_GAMES_IN_MEMORY"], clock=clock)
    return GameService(store, rules, clock=clock)


def _client_key(header: str | None):
    """Rate-limit key: the client IP (IPv6 grouped by /64, which one client
    usually controls). ``remote_addr`` has already been taken from
    X-Forwarded-For by ProxyFix when PROXY_HOPS > 0; a trusted single-value
    header (CLIENT_IP_HEADER) wins when it holds a valid address."""

    def key() -> str:
        raw = ""
        if header:
            raw = request.headers.get(header, "").split(",")[0].strip()
        try:
            ip = ipaddress.ip_address(raw or (request.remote_addr or ""))
        except ValueError:
            try:
                ip = ipaddress.ip_address(request.remote_addr or "")
            except ValueError:
                return request.remote_addr or "unknown"
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.ipv4_mapped:
                return str(ip.ipv4_mapped)
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
        return str(ip)

    return key


_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}


def create_app(overrides: dict[str, Any] | None = None) -> Flask:
    if not (overrides or {}).get("TESTING"):
        load_dotenv()  # tests must not pick up a developer's .env
    _configure_logging()
    settings = load_settings(overrides)
    if settings["IS_PRODUCTION"] and settings["ALLOWED_ORIGINS"] == [DEFAULT_ALLOWED_ORIGINS]:
        raise RuntimeError("ALLOWED_ORIGINS must be set to the frontend origin in production")

    app = Flask(__name__)
    app.config.update(settings)
    app.config["SECRET_KEY"] = secret = _secret_key(settings)
    app.config["RATELIMIT_STORAGE_URI"] = "memory://"
    app.config["RATELIMIT_HEADERS_ENABLED"] = True
    # Render terminates TLS at one proxy that appends the client to
    # X-Forwarded-For (PROXY_HOPS=1); only that many hops are trusted.
    hops = max(0, int(settings["PROXY_HOPS"]))
    if hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops)

    db = _postgrest(settings)
    leaderboard = _build_leaderboard(settings, db)
    app.extensions["lyric_match"] = AppState(
        catalogue=Catalogue(derive_key(secret, "song-id"), settings["CATALOG_DIR"]),
        snippets=_build_snippets(settings, db),
        games=_build_games(settings, db),
        leaderboard=leaderboard,
    )

    CORS(
        app,
        origins=settings["ALLOWED_ORIGINS"],
        methods=["GET", "POST"],
        allow_headers=["Content-Type"],
        max_age=600,
    )
    limiter = Limiter(_client_key(settings["CLIENT_IP_HEADER"]), app=app)
    # Route decorators hold the limiter weakly; keep it alive with the app.
    app.extensions["lyric_match_limiter"] = limiter
    register_error_handlers(app)
    app.register_blueprint(create_blueprint(limiter))

    @app.after_request
    def _security_headers(response):
        for name, value in _SECURITY_HEADERS.items():
            response.headers[name] = value
        if settings["IS_PRODUCTION"]:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    log.info(
        "app_ready gemini=%s openai=%s fake_llm=%s database=%s leaderboard=%s games=%s "
        "origins=%s daily_budget=%s proxy_hops=%s client_ip_header=%s",
        settings["GEMINI_MODEL"] if settings["GEMINI_API_KEY"] else "off",
        settings["OPENAI_MODEL"] if settings["OPENAI_API_KEY"] else "off",
        settings["FAKE_LLM"],
        "supabase" if db is not None else "off",
        "memory" if settings["FAKE_DB"] else ("on" if leaderboard is not None else "off"),
        type(app.extensions["lyric_match"].games.store).__name__,
        ",".join(settings["ALLOWED_ORIGINS"]),
        settings["MAX_LLM_CALLS_PER_DAY"],
        hops,
        settings["CLIENT_IP_HEADER"] or "-",
    )
    return app
