"""Snippet cache, persistent store hook, daily LLM budget, provider circuit
breakers, and per-round selection under one overall deadline."""

from __future__ import annotations

import json
import logging
import os
import random
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol

from .llm import GenerationError, SnippetGenerator, clean_snippet
from .songs import Song

log = logging.getLogger(__name__)

MAX_SONG_ATTEMPTS = 3
STORE_RECHECK_SECONDS = 3600.0
#: After a failed store lookup, try that song again this soon (not an hour later).
STORE_RETRY_SECONDS = 30.0
#: Songs looked up (in ONE request) in the persistent store when no LLM can be used.
MAX_STORE_PROBES = 20
CACHE_FILE_VERSION = 1
#: Do not start an LLM call with less than this much of the round deadline left.
MIN_LLM_WINDOW_SECONDS = 2.5
#: Extra wait past a call's own timeout before the request gives up on it.
CALL_GRACE_SECONDS = 0.25
#: At most this many provider calls run at once (hung calls included).
MAX_LLM_INFLIGHT = 4


def _utc_today() -> date:
    return datetime.now(UTC).date()


def _seconds_to_utc_midnight(now: float) -> float:
    current = datetime.fromtimestamp(now, UTC)
    tomorrow = datetime.combine(current.date(), datetime.min.time(), UTC).timestamp() + 86400
    return max(60.0, tomorrow - now)


class DailyBudget:
    """LLM call counter (all providers) that resets at UTC midnight, in process
    memory. Without Supabase this caps calls per process lifetime per day (a
    restart resets it); with Supabase, ``PersistentBudget`` is used instead."""

    def __init__(self, limit: int | None, today: Callable[[], date] | None = None):
        self.limit = limit
        self._today = today or _utc_today
        self._day = self._today()
        self._used = 0
        self._lock = threading.Lock()

    def _roll(self) -> None:
        today = self._today()
        if today != self._day:
            self._day, self._used = today, 0

    def remaining(self) -> int | None:
        if self.limit is None:
            return None
        with self._lock:
            self._roll()
            return max(0, self.limit - self._used)

    def try_consume(self) -> bool:
        if self.limit is None:
            return True
        with self._lock:
            self._roll()
            if self._used >= self.limit:
                return False
            self._used += 1
            return True


class SnippetCache:
    """Up to ``max_variants`` distinct snippets per song, keyed by Song.cache_key."""

    def __init__(self, max_variants: int, initial: dict[str, list[str]] | None = None):
        self.max_variants = max_variants
        self._data: dict[str, list[str]] = {}
        self._lock = threading.Lock()
        for key, variants in (initial or {}).items():
            for text in variants:
                self.add(key, text)

    def add(self, key: str, text: str) -> None:
        with self._lock:
            variants = self._data.setdefault(key, [])
            if text not in variants:
                variants.append(text)
                del variants[: -self.max_variants]

    def get(self, key: str) -> list[str]:
        with self._lock:
            return list(self._data.get(key, ()))

    def snapshot(self) -> dict[str, list[str]]:
        with self._lock:
            return {k: list(v) for k, v in self._data.items()}


def load_cache_file(path: str | os.PathLike | None) -> dict[str, list[str]]:
    if not path or not Path(path).is_file():
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        snippets = data["snippets"]
        result = {
            str(key): [s for s in map(clean_snippet, variants) if s]
            for key, variants in snippets.items()
            if isinstance(variants, list)
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        log.exception("snippet_cache_unreadable path=%s", path)
        return {}
    log.info("snippet_cache_loaded path=%s songs=%d", path, len(result))
    return result


def save_cache_file(path: str | os.PathLike, snippets: dict[str, list[str]]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": CACHE_FILE_VERSION, "snippets": snippets}
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, target)


class SnippetStore(Protocol):
    """Persistent snippet storage (Supabase). Implementations never raise.

    ``fetch`` returns None (not []) when the lookup itself failed, so a database
    blip is not mistaken for "nothing stored"."""

    def fetch(self, song: Song) -> list[str] | None: ...

    def fetch_many(self, songs: Sequence[Song]) -> dict[str, list[str]] | None: ...

    def save(self, song: Song, text: str, provider: str) -> bool: ...


class ProviderBreaker:
    """Per-provider circuit breaker: skip a provider that just failed in a way
    that will not change soon (quota, bad key/model, repeated timeouts), so it
    neither burns the budget nor the round deadline."""

    AUTH_COOLDOWN = 3600.0
    RATE_LIMIT_COOLDOWN = 60.0
    FAILURE_COOLDOWN = 60.0
    FAILURES_TO_OPEN = 2

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._until: dict[str, float] = {}
        self._failures: dict[str, int] = {}
        self._lock = threading.Lock()

    def is_open(self, name: str) -> bool:
        with self._lock:
            return self._until.get(name, 0.0) > self._clock()

    def record_success(self, name: str) -> None:
        with self._lock:
            self._failures.pop(name, None)

    def record_failure(self, name: str, err: GenerationError | None) -> None:
        now = self._clock()
        status = err.status if err else None
        cooldown = 0.0
        with self._lock:
            if err is not None and err.daily_quota:
                cooldown = _seconds_to_utc_midnight(now)
            elif status == 429:
                cooldown = min(err.retry_after or self.RATE_LIMIT_COOLDOWN, 3600.0)
            elif status in (400, 401, 403, 404):
                cooldown = self.AUTH_COOLDOWN
            else:
                count = self._failures.get(name, 0) + 1
                self._failures[name] = count
                if count >= self.FAILURES_TO_OPEN:
                    cooldown = self.FAILURE_COOLDOWN
            if cooldown:
                self._failures.pop(name, None)
                self._until[name] = max(self._until.get(name, 0.0), now + cooldown)
        if cooldown:
            log.warning("llm_provider_paused provider=%s seconds=%d", name, int(cooldown))


class _NoDeadline:
    def remaining(self) -> float:
        return float("inf")


class Deadline:
    """Monotonic per-request deadline."""

    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._end = clock() + seconds

    def remaining(self) -> float:
        return self._end - self._clock()


class SnippetService:
    """Picks songs and snippets: memory cache -> persistent store -> LLM providers.

    Providers are tried in order (Gemini, then OpenAI); each call that spends
    API quota counts against the shared daily budget. Every round request runs
    under one deadline: provider calls get at most the time left (and run on a
    bounded set of helper threads, so a hung SDK call can never hold the request
    thread past the deadline), and once too little time is left the round is
    served from cache or fails fast.
    """

    def __init__(
        self,
        generators: SnippetGenerator | Sequence[SnippetGenerator],
        cache: SnippetCache,
        budget: DailyBudget,
        cache_hit_probability: float = 0.85,
        rng: random.Random | None = None,
        store: SnippetStore | None = None,
        store_recheck_seconds: float = STORE_RECHECK_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        deadline_seconds: float = 12.0,
        call_timeout_seconds: float = 8.0,
        breaker: ProviderBreaker | None = None,
        max_inflight: int = MAX_LLM_INFLIGHT,
    ):
        if isinstance(generators, Sequence):
            self.generators = list(generators)
        else:
            self.generators = [generators]
        self.cache = cache
        self.budget = budget
        self.cache_hit_probability = cache_hit_probability
        self.store = store
        self.deadline_seconds = deadline_seconds
        self.call_timeout_seconds = call_timeout_seconds
        self.breaker = breaker or ProviderBreaker()
        self.min_llm_window = MIN_LLM_WINDOW_SECONDS
        self._rng = rng or random.SystemRandom()
        self._store_checked: dict[str, float] = {}
        self._store_recheck = store_recheck_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._inflight_keys: dict[str, threading.Event] = {}
        self._call_slots = threading.BoundedSemaphore(max(1, max_inflight))

    def _usable(self) -> list[SnippetGenerator]:
        return [
            g
            for g in self.generators
            if g.available and not self.breaker.is_open(getattr(g, "name", type(g).__name__))
        ]

    def can_generate(self) -> bool:
        available = self._usable()
        if not available:
            return False
        return any(not g.uses_quota for g in available) or self.budget.remaining() != 0

    def has_cached(self, song: Song) -> bool:
        return bool(self.cache.get(song.cache_key))

    # --- persistent store ------------------------------------------------------

    def _due_for_store(self, song: Song, now: float) -> bool:
        last = self._store_checked.get(song.cache_key)
        return last is None or now >= last

    def _mark_checked(self, keys: Sequence[str], ok: bool) -> None:
        delay = self._store_recheck if ok else STORE_RETRY_SECONDS
        until = self._clock() + delay
        with self._lock:
            for key in keys:
                self._store_checked[key] = until

    def _load_from_store(self, song: Song) -> list[str]:
        """On a memory miss, pull stored snippets (at most once per recheck window)."""
        if self.store is None:
            return []
        with self._lock:
            if not self._due_for_store(song, self._clock()):
                return []
            # Claim the window now so concurrent requests don't all query it.
            self._store_checked[song.cache_key] = self._clock() + STORE_RETRY_SECONDS
        texts = self.store.fetch(song)
        self._mark_checked([song.cache_key], texts is not None)
        for text in texts or ():
            if clean_snippet(text):
                self.cache.add(song.cache_key, text)
        return self.cache.get(song.cache_key)

    def _probe_store(self, pool: Sequence[Song]) -> list[Song]:
        """One batched store lookup for songs not checked recently; returns the
        songs that now have cached snippets."""
        if self.store is None:
            return []
        now = self._clock()
        with self._lock:
            due = [s for s in pool if self._due_for_store(s, now)]
        if not due:
            return []
        probe = self._rng.sample(due, k=min(MAX_STORE_PROBES, len(due)))
        found = self.store.fetch_many(probe)
        self._mark_checked([s.cache_key for s in probe], found is not None)
        for song in probe:
            for text in (found or {}).get(song.cache_key, ()):
                if clean_snippet(text):
                    self.cache.add(song.cache_key, text)
        return [s for s in probe if self.has_cached(s)]

    # --- providers -------------------------------------------------------------

    def _call(self, generator: SnippetGenerator, song: Song, timeout: float) -> str | None:
        """One provider call, capped at ``timeout`` seconds of this thread's time."""
        name = getattr(generator, "name", type(generator).__name__)
        if not generator.uses_quota:
            return clean_snippet(generator.generate(song, timeout=timeout))
        if not self._call_slots.acquire(blocking=False):
            log.warning("llm_busy provider=%s song_id=%s", name, song.id)
            return None
        outcome: dict[str, object] = {}
        done = threading.Event()

        def run() -> None:
            try:
                outcome["text"] = generator.generate(song, timeout=timeout)
            except GenerationError as exc:
                outcome["error"] = exc
            except Exception as exc:  # adapters raise GenerationError; belt and braces
                outcome["error"] = GenerationError(name, type(exc).__name__)
            finally:
                self._call_slots.release()
                done.set()

        threading.Thread(target=run, name=f"llm-{name}", daemon=True).start()
        if not done.wait(timeout + CALL_GRACE_SECONDS):
            log.warning("llm_deadline_exceeded provider=%s song_id=%s", name, song.id)
            self.breaker.record_failure(name, None)
            return None
        error = outcome.get("error")
        if isinstance(error, GenerationError):
            log.warning(
                "llm_generator_error provider=%s song_id=%s error=%s status=%s",
                name,
                song.id,
                error.error,
                error.status,
            )
            self.breaker.record_failure(name, error)
            return None
        self.breaker.record_success(name)
        return clean_snippet(outcome.get("text"))

    def generate(self, song: Song, deadline: Deadline | None = None) -> tuple[str, str] | None:
        """(snippet, provider name) from the first provider that succeeds in time."""
        deadline = deadline or _NoDeadline()
        for generator in self._usable():
            remaining = deadline.remaining()
            if generator.uses_quota and remaining < self.min_llm_window:
                log.warning("llm_skipped_deadline song_id=%s", song.id)
                return None
            if generator.uses_quota and not self.budget.try_consume():
                log.warning("llm_budget_exhausted")
                return None
            timeout = min(self.call_timeout_seconds, remaining - CALL_GRACE_SECONDS * 2)
            text = self._call(generator, song, timeout)
            if text:
                return text, getattr(generator, "name", type(generator).__name__)
        return None

    def _generate_once(self, song: Song, deadline: Deadline | None) -> tuple[str, str] | None:
        """Like ``generate``, but concurrent requests for the same uncached song
        share one provider call instead of each paying for it."""
        key = song.cache_key
        with self._lock:
            event = self._inflight_keys.get(key)
            owner = event is None
            if owner:
                event = self._inflight_keys[key] = threading.Event()
        if not owner:
            wait = (deadline or _NoDeadline()).remaining() - CALL_GRACE_SECONDS
            event.wait(max(0.0, min(wait, self.call_timeout_seconds * 2)))
            variants = self.cache.get(key)
            return (self._rng.choice(variants), "cache") if variants else None
        try:
            return self.generate(song, deadline)
        finally:
            with self._lock:
                self._inflight_keys.pop(key, None)
            event.set()

    def snippet_for(self, song: Song, deadline: Deadline | None = None) -> str | None:
        variants = self.cache.get(song.cache_key) or self._load_from_store(song)
        if variants and (
            len(variants) >= self.cache.max_variants
            or self._rng.random() < self.cache_hit_probability
        ):
            return self._rng.choice(variants)
        result = self._generate_once(song, deadline)
        if result:
            text, provider = result
            if provider != "cache":
                self.cache.add(song.cache_key, text)
                if self.store is not None:
                    self.store.save(song, text, provider)
            return text
        return self._rng.choice(variants) if variants else None

    def _pick(self, pool: Sequence[Song], deadline: Deadline) -> tuple[Song, str] | None:
        if not pool:
            return None
        if not self.can_generate():
            cached = [s for s in pool if self.has_cached(s)]
            if not cached:
                cached = self._probe_store(pool)
            pool = cached
            if not pool:
                return None
        for song in self._rng.sample(list(pool), k=min(MAX_SONG_ATTEMPTS, len(pool))):
            text = self.snippet_for(song, deadline)
            if text:
                return song, text
            if deadline.remaining() < self.min_llm_window and not self.has_cached(song):
                break
        cached = [s for s in pool if self.has_cached(s)]
        if cached:
            song = self._rng.choice(cached)
            return song, self._rng.choice(self.cache.get(song.cache_key))
        return None

    def pick_round(
        self,
        pool: Sequence[Song],
        fallback: Sequence[Song] | None = None,
        deadline: Deadline | None = None,
    ) -> tuple[Song, str] | None:
        """Choose a song from ``pool`` and get a snippet for it.

        Tries up to MAX_SONG_ATTEMPTS different songs within the deadline. When
        no LLM can be used, only songs with cached (or stored) snippets are
        considered. If ``pool`` yields nothing, ``fallback`` (a superset, e.g.
        the pool without the player's exclude list) is tried the same way.
        """
        deadline = deadline or Deadline(self.deadline_seconds)
        picked = self._pick(pool, deadline)
        if picked is None and fallback is not None and len(fallback) > len(pool):
            picked = self._pick(fallback, deadline)
        return picked
