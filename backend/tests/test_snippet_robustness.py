"""LLM robustness (audit-backend H1, H3, M1-M4, M7, L1, L4; audit-security M1):
deadlines, no SDK retries, circuit breakers, persistent budget, store errors."""

from __future__ import annotations

import threading
import time

import httpx2
import pytest
from conftest import FIXTURE_CATALOG, StubGenerator
from fake_postgrest import FakePostgrest

from lyric_match.keys import derive_key
from lyric_match.llm import GeminiGenerator, GenerationError, OpenAIGenerator, classify_error
from lyric_match.snippets import (
    DailyBudget,
    Deadline,
    ProviderBreaker,
    SnippetCache,
    SnippetService,
)
from lyric_match.songs import Catalogue
from lyric_match.supabase import PersistentBudget, PostgrestClient, SupabaseSnippetStore

SONGS = Catalogue(derive_key("k", "song-id"), FIXTURE_CATALOG).songs


class HangingGenerator:
    """A provider whose SDK call never returns (until released)."""

    uses_quota = True
    available = True

    def __init__(self, name="hang"):
        self.name = name
        self.release = threading.Event()
        self.started = 0
        self.timeouts: list[float | None] = []
        self._lock = threading.Lock()

    def generate(self, song, timeout=None):
        with self._lock:
            self.started += 1
            self.timeouts.append(timeout)
        self.release.wait(30)
        return "late line one\nlate line two"


class ErrorGenerator(StubGenerator):
    def __init__(self, error, **kw):
        super().__init__(**kw)
        self.error = error

    def generate(self, song, timeout=None):
        self.calls.append(song.id)
        raise self.error


def service(generators, budget=None, **kw):
    kw.setdefault("cache_hit_probability", 1.0)
    svc = SnippetService(
        generators=generators,
        cache=SnippetCache(3),
        budget=budget or DailyBudget(100),
        **kw,
    )
    svc.min_llm_window = 0.3  # tests use sub-second deadlines
    return svc


# --- H1: one overall deadline, no SDK retries -----------------------------------


def test_hung_provider_cannot_hold_the_request_past_the_deadline():
    gen = HangingGenerator()
    svc = service([gen], deadline_seconds=1.0, call_timeout_seconds=8)
    start = time.monotonic()
    assert svc.pick_round(list(SONGS)) is None
    elapsed = time.monotonic() - start
    assert elapsed < 1.6, elapsed
    # The call was told how long it may take (never the full 8 s).
    assert gen.timeouts and all(t is not None and t <= 1.0 for t in gen.timeouts)
    gen.release.set()


def test_deadline_falls_back_to_a_cached_song():
    gen = HangingGenerator()
    svc = service([gen], deadline_seconds=1.0, cache_hit_probability=0.0)
    cached = SONGS[0]
    svc.cache.add(cached.cache_key, "cached one\ncached two")
    picks = {svc.pick_round(list(SONGS[1:4]) + [cached])[0] for _ in range(1)}
    assert picks == {cached}
    gen.release.set()


def test_hung_calls_are_bounded_and_later_requests_fail_fast():
    gen = HangingGenerator()
    svc = service([gen], deadline_seconds=0.8, max_inflight=2, breaker=ProviderBreaker())
    svc.breaker.FAILURES_TO_OPEN = 99  # isolate the in-flight cap from the breaker
    svc.pick_round([SONGS[0]])
    svc.pick_round([SONGS[1]])
    assert gen.started == 2
    start = time.monotonic()
    assert svc.pick_round([SONGS[2]]) is None
    assert time.monotonic() - start < 0.3  # no free slot: no new thread, no waiting
    assert gen.started == 2
    gen.release.set()


def test_openai_client_never_retries_or_sleeps_on_retry_after(monkeypatch):
    from openai import OpenAI

    requests = []

    def handler(request):
        requests.append(request)
        return httpx2.Response(
            429,
            headers={"retry-after": "100"},
            json={"error": {"code": "insufficient_quota", "message": "quota", "type": "x"}},
        )

    gen = OpenAIGenerator("sk-dummy", "m", 7)
    built = gen._get_client()
    gen._client = OpenAI(
        api_key="sk-dummy",
        timeout=built.timeout,
        max_retries=built.max_retries,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    with pytest.raises(GenerationError) as info:
        gen.generate(SONGS[0], timeout=3)
    assert len(requests) == 1 and sleeps == []
    assert info.value.status == 429 and info.value.daily_quota
    assert info.value.retry_after == 100


def test_openai_call_gets_the_per_call_timeout():
    calls = []

    class Responses:
        def create(self, **kwargs):
            calls.append(kwargs)
            return type("R", (), {"output_text": '{"lyrics": "a b\\nc d"}'})()

    gen = OpenAIGenerator("sk-dummy", "m", 7)
    gen._client = type("C", (), {"responses": Responses()})()
    gen.generate(SONGS[0], timeout=2.5)
    assert calls[0]["timeout"] == 2.5
    assert calls[0]["max_output_tokens"] <= 1024


# --- H3: Gemini config -------------------------------------------------------------


def test_gemini_config_disables_continuation_and_caps_output():
    gen = GeminiGenerator("dummy", "model-x", 8, thinking_level="low")
    config = gen.build_config(timeout=3.0)
    assert config.automatic_continuation is False
    assert config.automatic_function_calling.disable is True
    assert config.max_output_tokens == 1024
    assert config.http_options.timeout == 3000  # milliseconds, per call
    assert str(config.thinking_config.thinking_level).lower().endswith("low")
    assert config.response_schema.required == ["lyrics"]
    assert GeminiGenerator("d", "m", 8).build_config().thinking_config is None


def test_gemini_generate_sends_that_config():
    seen = []

    class Models:
        def generate_content(self, model, contents, config):
            seen.append(config)
            return type("R", (), {"text": '{"lyrics": "x y\\nz w"}'})()

    gen = GeminiGenerator("dummy", "model-x", 8)
    gen._client = type("C", (), {"models": Models()})()
    assert gen.generate(SONGS[0], timeout=2) == "x y\nz w"
    assert seen[0].automatic_continuation is False and seen[0].http_options.timeout == 2000


# --- M1: circuit breaker ---------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "skipped"),
    [
        (GenerationError("bad", "AuthenticationError", status=401), True),
        (GenerationError("bad", "NotFoundError", status=404), True),
        (GenerationError("bad", "RateLimitError", status=429, retry_after=30), True),
        (GenerationError("bad", "RateLimitError", status=429, daily_quota=True), True),
        # Network errors: two in a row pause it (one blip alone does not, see below).
        (GenerationError("bad", "APIConnectionError"), False),
    ],
)
def test_broken_provider_is_skipped_without_spending_budget(error, skipped):
    broken = ErrorGenerator(error, name="bad")
    good = StubGenerator(name="good")
    budget = DailyBudget(100)
    svc = service([broken, good], budget=budget, cache_hit_probability=0.0)
    for song in SONGS[:5]:
        assert svc.pick_round([song]) is not None
    assert len(good.calls) == 5
    assert len(broken.calls) == (1 if skipped else 2)
    assert budget.remaining() == 100 - 5 - len(broken.calls)


def test_repeated_failures_open_the_breaker_until_cooldown():
    now = [1000.0]
    breaker = ProviderBreaker(clock=lambda: now[0])
    breaker.record_failure("p", GenerationError("p", "Timeout"))
    assert not breaker.is_open("p")
    breaker.record_failure("p", GenerationError("p", "Timeout"))
    assert breaker.is_open("p")
    now[0] += 61
    assert not breaker.is_open("p")


def test_classify_gemini_daily_quota():
    class ClientError(Exception):
        code = 429
        status = "RESOURCE_EXHAUSTED"

    err = classify_error("gemini", ClientError("Quota exceeded for GenerateRequestsPerDay"))
    assert err.status == 429 and err.daily_quota


# --- M3 / security M1: persistent, shared, atomic budget ---------------------------


def test_persistent_budget_survives_restart_and_is_shared():
    db = FakePostgrest()
    first = PersistentBudget(
        PostgrestClient("https://x.supabase.co", "k", transport=db.transport), 3
    )
    assert [first.try_consume() for _ in range(2)] == [True, True]
    # A "restarted" process (new object, same database) continues the count.
    second = PersistentBudget(
        PostgrestClient("https://x.supabase.co", "k", transport=db.transport), 3
    )
    assert second.try_consume() is True
    assert second.try_consume() is False
    assert second.remaining() == 0
    assert first.try_consume() is False


def test_persistent_budget_is_atomic_under_threads():
    db = FakePostgrest()
    budget = PersistentBudget(
        PostgrestClient("https://x.supabase.co", "k", transport=db.transport), 25
    )
    results = []

    def worker():
        for _ in range(10):
            results.append(budget.try_consume())

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 25


def test_memory_budget_is_thread_safe():
    budget = DailyBudget(25)
    results = []
    threads = [
        threading.Thread(target=lambda: results.extend(budget.try_consume() for _ in range(10)))
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 25


# --- M2: exclude fallback --------------------------------------------------------


def test_cache_only_falls_back_when_exclude_removes_every_cached_song():
    svc = service([StubGenerator()], budget=DailyBudget(0))
    cached = SONGS[:3]
    for song in cached:
        svc.cache.add(song.cache_key, "a line\nb line")
    preferred = [s for s in SONGS if s not in cached]
    assert svc.pick_round(preferred) is None
    song, _ = svc.pick_round(preferred, fallback=list(SONGS))
    assert song in cached


# --- M4 / L4: store errors and batched probes ---------------------------------------


def test_transient_store_error_is_retried_soon_not_after_an_hour():
    db = FakePostgrest()
    store = SupabaseSnippetStore(
        PostgrestClient("https://x.supabase.co", "k", transport=db.transport)
    )
    song = SONGS[0]
    db.snippets.append({"song_key": song.cache_key, "lyrics": "stored a\nstored b"})
    now = [0.0]
    svc = service([StubGenerator()], budget=DailyBudget(0), store=store, clock=lambda: now[0])
    db.fail = "500"
    assert svc.pick_round([song]) is None
    db.fail = None
    assert svc.pick_round([song]) is None  # inside the short retry window
    now[0] += 31
    assert svc.pick_round([song]) == (song, "stored a\nstored b")


def test_no_llm_path_probes_the_store_in_one_request():
    db = FakePostgrest()
    store = SupabaseSnippetStore(
        PostgrestClient("https://x.supabase.co", "k", transport=db.transport)
    )
    tricky = next(s for s in SONGS if "'" in s.title)
    db.snippets.append({"song_key": tricky.cache_key, "lyrics": "stored a\nstored b"})
    svc = service([GeminiGenerator(None, "m", 5)], store=store)
    assert svc.pick_round(list(SONGS)) == (tricky, "stored a\nstored b")
    gets = [r for r in db.requests if r.method == "GET"]
    assert len(gets) == 1


# --- L1: concurrent requests for one uncached song share one call --------------------


def test_same_song_generated_once_under_concurrency():
    class Slow(StubGenerator):
        def generate(self, song, timeout=None):
            time.sleep(0.3)
            return super().generate(song, timeout)

    gen = Slow()
    svc = service([gen], cache_hit_probability=0.0)
    song = SONGS[0]
    results = []
    threads = [
        threading.Thread(
            target=lambda: results.append(svc.pick_round([song], deadline=Deadline(5)))
        )
        for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(gen.calls) == 1
    assert all(r is not None and r[0] is song for r in results)
