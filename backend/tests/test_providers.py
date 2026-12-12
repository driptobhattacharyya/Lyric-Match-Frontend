"""LLM provider chain, Hindi script rules and the OpenAI adapter (SDK mocked)."""

import json

import pytest
from conftest import StubGenerator, assert_error, new_round

from lyric_match.config import load_settings, parse_llm_providers
from lyric_match.llm import (
    DeepSeekGenerator,
    FakeGenerator,
    GeminiGenerator,
    OpenAIGenerator,
    build_prompt,
    clean_snippet,
)
from lyric_match.songs import Song

DEVANAGARI = "तुम ही हो\nअब तुम"
EN_SONG = Song("abc", "Paper Lanterns", "The Imaginary Band", 2014, "en", "en-alpha")
HI_SONG = Song("def", "Chaand Ki Raat", "Kalpit Gayak", 1995, "hi", "hi-one", "Kalpana Nagar")


def test_clean_snippet_rejects_devanagari_and_other_scripts():
    assert clean_snippet("placeholder romanised line\nanother line") is not None
    assert clean_snippet("café naïve line") is not None
    assert clean_snippet(DEVANAGARI) is None
    assert clean_snippet("mixed line तुम\nline two") is None
    assert clean_snippet("مرحبا line") is None


def test_prompt_asks_for_romanised_hindi_and_includes_film():
    prompt = build_prompt(HI_SONG)
    assert "romanised Hindi" in prompt and "Never use Devanagari" in prompt
    assert '"Chaand Ki Raat" by Kalpit Gayak from the film "Kalpana Nagar"' in prompt
    en = build_prompt(EN_SONG)
    assert "Devanagari" not in en and "film" not in en
    assert '"Paper Lanterns" by The Imaginary Band.' in en


# --- chain ----------------------------------------------------------------------


def _client(make_app, generators, **config):
    app = make_app(SNIPPET_GENERATOR=generators, **config)
    return app, app.test_client()


@pytest.mark.parametrize(
    "failure", [None, "", DEVANAGARI, RuntimeError("quota exceeded: 429 RESOURCE_EXHAUSTED")]
)
def test_openai_used_when_gemini_fails(make_app, failure):
    gemini = StubGenerator(responses=[failure], name="gemini")
    openai = StubGenerator(responses=["placeholder from openai\nsecond line"], name="openai")
    app, client = _client(make_app, [gemini, openai])
    body = new_round(client)
    assert body["lyrics"] == "placeholder from openai\nsecond line"
    assert gemini.calls == openai.calls  # same song
    # Both calls count against the shared daily budget.
    assert app.extensions["lyric_match"].snippets.budget.remaining() == 198


def test_gemini_success_skips_openai(make_app):
    gemini = StubGenerator(name="gemini")
    openai = StubGenerator(name="openai")
    _, client = _client(make_app, [gemini, openai])
    new_round(client)
    assert len(gemini.calls) == 1 and openai.calls == []


def test_both_fail_moves_to_next_song_then_503(make_app):
    gemini = StubGenerator(responses=[None] * 3, name="gemini")
    openai = StubGenerator(responses=[DEVANAGARI] * 3, name="openai")
    _, client = _client(make_app, [gemini, openai])
    assert_error(client.post("/api/rounds", json={}), 503, "llm_unavailable")
    assert len(set(gemini.calls)) == 3 and gemini.calls == openai.calls


def test_only_openai_configured(make_app):
    openai = StubGenerator(name="openai")
    _, client = _client(make_app, [GeminiGenerator(None, "m", 5), openai])
    new_round(client)
    assert len(openai.calls) == 1


def test_budget_counts_across_providers(make_app):
    gemini = StubGenerator(responses=[None] * 10, name="gemini")
    openai = StubGenerator(name="openai")
    app, client = _client(make_app, [gemini, openai], MAX_LLM_CALLS_PER_DAY=3)
    new_round(client)  # gemini fails, openai succeeds: 2 calls
    assert app.extensions["lyric_match"].snippets.budget.remaining() == 1
    # Gemini's third call fails and the budget is gone: OpenAI is not tried.
    response = client.post("/api/rounds", json={"exclude": [gemini.calls[0]]})
    assert_error(response, 503, "llm_unavailable")
    assert len(gemini.calls) == 2 and len(openai.calls) == 1
    # The cached song can still be served.
    assert new_round(client)["lyrics"].startswith("placeholder line A")


def test_fake_llm_ignores_keys(make_app):
    app = make_app(SNIPPET_GENERATOR=None, FAKE_LLM=True, GEMINI_API_KEY="k", OPENAI_API_KEY="k")
    gens = app.extensions["lyric_match"].snippets.generators
    assert len(gens) == 1 and isinstance(gens[0], FakeGenerator)


def test_default_chain_order(make_app):
    app = make_app(
        SNIPPET_GENERATOR=None,
        DEEPSEEK_API_KEY="d",
        DEEPSEEK_MODEL="deepseek-test-model",
        GEMINI_API_KEY="g",
        OPENAI_API_KEY="o",
    )
    gens = app.extensions["lyric_match"].snippets.generators
    assert [type(g) for g in gens] == [DeepSeekGenerator, GeminiGenerator, OpenAIGenerator]
    assert all(g.available for g in gens)


def test_configured_chain_order_and_ready_log(make_app, caplog):
    caplog.set_level("INFO")
    app = make_app(
        SNIPPET_GENERATOR=None,
        LLM_PROVIDERS="openai, deepseek",
        DEEPSEEK_API_KEY="d",
        DEEPSEEK_MODEL="deepseek-test-model",
        GEMINI_API_KEY="g",
        OPENAI_API_KEY=None,
    )
    gens = app.extensions["lyric_match"].snippets.generators
    assert [g.name for g in gens] == ["openai", "deepseek"]
    assert [g.available for g in gens] == [False, True]
    assert "llm=openai:off,deepseek:deepseek-test-model " in caplog.text


def test_deepseek_key_without_model_is_off_with_warning(make_app, caplog):
    caplog.set_level("INFO")
    app = make_app(SNIPPET_GENERATOR=None, DEEPSEEK_API_KEY="d-SECRET", DEEPSEEK_MODEL=None)
    deepseek = app.extensions["lyric_match"].snippets.generators[0]
    assert isinstance(deepseek, DeepSeekGenerator) and not deepseek.available
    assert "DEEPSEEK_API_KEY is set but DEEPSEEK_MODEL is not" in caplog.text
    assert "llm=deepseek:off,gemini:off,openai:off" in caplog.text
    assert "SECRET" not in caplog.text
    # No provider at all: same behaviour as before (cache only, then llm_unavailable).
    client = app.test_client()
    assert client.get("/api/meta").status_code == 200
    assert_error(client.post("/api/rounds", json={}), 503, "llm_unavailable")


def test_llm_providers_parsing(monkeypatch, caplog):
    assert parse_llm_providers(None) == ["deepseek", "gemini", "openai"]
    assert parse_llm_providers(" ") == ["deepseek", "gemini", "openai"]
    assert parse_llm_providers("OpenAI, deepseek,,openai") == ["openai", "deepseek"]
    monkeypatch.setenv("LLM_PROVIDERS", "gemini")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "d")
    monkeypatch.setenv("DEEPSEEK_MODEL", "  ")
    monkeypatch.setenv("DEEPSEEK_TIMEOUT_SECONDS", "9")
    settings = load_settings()
    assert settings["LLM_PROVIDERS"] == ["gemini"]
    assert settings["DEEPSEEK_API_KEY"] == "d" and settings["DEEPSEEK_MODEL"] is None
    assert settings["DEEPSEEK_TIMEOUT_SECONDS"] == 9.0
    assert settings["DEEPSEEK_BASE_URL"] == "https://api.deepseek.com"
    monkeypatch.delenv("DEEPSEEK_TIMEOUT_SECONDS")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://proxy.example.com/v1/")
    settings = load_settings()
    assert settings["DEEPSEEK_TIMEOUT_SECONDS"] == 15.0
    assert settings["DEEPSEEK_BASE_URL"] == "https://proxy.example.com/v1"
    monkeypatch.setenv("DEEPSEEK_TIMEOUT_SECONDS", "soon")
    with pytest.raises(RuntimeError, match="DEEPSEEK_TIMEOUT_SECONDS"):
        load_settings()


def test_unknown_llm_providers_are_skipped_with_warning(make_app, caplog):
    caplog.set_level("INFO")
    assert parse_llm_providers("groq, openai,claude") == ["openai"]
    assert "unknown provider(s) groq,claude, skipped" in caplog.text
    # Only unknown names (e.g. a leftover removed provider): the default order.
    assert parse_llm_providers("groq") == ["deepseek", "gemini", "openai"]
    app = make_app(SNIPPET_GENERATOR=None, LLM_PROVIDERS="groq,gemini", GEMINI_API_KEY="g")
    gens = app.extensions["lyric_match"].snippets.generators
    assert [g.name for g in gens] == ["gemini"]
    assert "llm=gemini:" in caplog.text


def test_keys_never_logged(make_app, caplog):
    make_app(
        SNIPPET_GENERATOR=None,
        GEMINI_API_KEY="gem-SECRET-1",
        OPENAI_API_KEY="sk-SECRET-2",
        SUPABASE_URL="https://db.example.supabase.co",
        SUPABASE_SERVICE_ROLE_KEY="sb_secret_SECRET-3",
    )
    assert "SECRET" not in caplog.text


# --- OpenAI adapter --------------------------------------------------------------


class _FakeResponses:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return type("Resp", (), {"output_text": out})()


def _openai_with(outputs, effort="low"):
    gen = OpenAIGenerator("sk-dummy", "gpt-test-mini", 7, reasoning_effort=effort)
    responses = _FakeResponses(outputs)
    gen._client = type("Client", (), {"responses": responses})()
    return gen, responses


def test_openai_structured_output_request():
    gen, responses = _openai_with([json.dumps({"lyrics": "placeholder one\nplaceholder two"})])
    assert gen.generate(HI_SONG) == "placeholder one\nplaceholder two"
    call = responses.calls[0]
    assert call["model"] == "gpt-test-mini"
    assert call["store"] is False
    fmt = call["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True
    assert fmt["schema"]["required"] == ["lyrics"]
    assert fmt["schema"]["additionalProperties"] is False
    assert call["reasoning"] == {"effort": "low"}
    assert "romanised Hindi" in call["input"]


def test_openai_without_reasoning_effort():
    gen, responses = _openai_with([json.dumps({"lyrics": "a line\nb line"})], effort=None)
    gen.generate(EN_SONG)
    assert "reasoning" not in responses.calls[0]


def test_openai_handles_bad_output_and_errors(caplog):
    gen, _ = _openai_with(
        [
            None,
            "not json",
            json.dumps({"lyrics": ""}),
            json.dumps({"lyrics": DEVANAGARI}),
            json.dumps(["list"]),
            RuntimeError("boom sk-dummy"),
        ]
    )
    for _ in range(6):
        assert gen.generate(EN_SONG) is None
    assert "sk-dummy" not in caplog.text


def test_openai_client_built_with_timeout():
    gen = OpenAIGenerator("sk-dummy", "m", 7)
    client = gen._get_client()
    assert client.timeout == 7 and client.max_retries == 1
    assert not OpenAIGenerator(None, "m", 7).available
    assert OpenAIGenerator(None, "m", 7).generate(EN_SONG) is None


# --- DeepSeek adapter --------------------------------------------------------------


class _FakeCompletions:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        if isinstance(out, tuple):  # (content, reasoning_content)
            content, reasoning = out
        else:
            content, reasoning = out, None
        message = type("Msg", (), {"content": content, "reasoning_content": reasoning})()
        return type("Resp", (), {"choices": [type("Choice", (), {"message": message})()]})()


def _deepseek_with(outputs, model="deepseek-test-model"):
    gen = DeepSeekGenerator("sk-dummy", model, 7)
    completions = _FakeCompletions(outputs)
    chat = type("Chat", (), {"completions": completions})()
    gen._client = type("Client", (), {"chat": chat})()
    return gen, completions


def test_deepseek_json_mode_request():
    gen, completions = _deepseek_with([json.dumps({"lyrics": "placeholder one\nplaceholder two"})])
    assert gen.generate(HI_SONG) == "placeholder one\nplaceholder two"
    call = completions.calls[0]
    assert call["model"] == "deepseek-test-model"
    assert call["response_format"] == {"type": "json_object"}
    assert call["messages"] == [{"role": "user", "content": build_prompt(HI_SONG)}]
    assert "JSON" in build_prompt(HI_SONG)


def test_deepseek_uses_content_not_reasoning(caplog):
    reasoning = json.dumps({"lyrics": "thinking line one\nthinking line two"})
    gen, _ = _deepseek_with(
        [
            (json.dumps({"lyrics": "placeholder one\nplaceholder two"}), "let me think"),
            (None, reasoning),
            ("", reasoning),
            ("   ", reasoning),
        ]
    )
    assert gen.generate(EN_SONG) == "placeholder one\nplaceholder two"
    for _ in range(3):
        assert gen.generate(EN_SONG) is None
    assert "llm_empty_response provider=deepseek" in caplog.text


def test_deepseek_handles_bad_json_and_errors(caplog):
    gen, _ = _deepseek_with(
        [
            "not json",
            json.dumps({"text": "wrong key"}),
            json.dumps({"lyrics": DEVANAGARI}),
            RuntimeError("boom sk-dummy"),
        ]
    )
    for _ in range(4):
        assert gen.generate(EN_SONG) is None
    assert "llm_unusable_response provider=deepseek" in caplog.text
    assert "llm_call_failed provider=deepseek" in caplog.text
    assert "sk-dummy" not in caplog.text


def test_deepseek_missing_model_or_key_is_unavailable():
    gen, completions = _deepseek_with([], model=None)
    assert not gen.available
    assert gen.generate(EN_SONG) is None and completions.calls == []
    assert not DeepSeekGenerator(None, "deepseek-test-model", 7).available


def test_deepseek_client_base_url_default_and_override():
    client = DeepSeekGenerator("sk-dummy", "deepseek-test-model", 7)._get_client()
    assert str(client.base_url).rstrip("/") == "https://api.deepseek.com"
    assert client.timeout == 7 and client.max_retries == 1
    custom = DeepSeekGenerator("sk-dummy", "m", 7, base_url="https://proxy.example.com/v1")
    assert str(custom._get_client().base_url).rstrip("/") == "https://proxy.example.com/v1"


def test_deepseek_base_url_setting_reaches_client(make_app):
    app = make_app(
        SNIPPET_GENERATOR=None,
        DEEPSEEK_API_KEY="d",
        DEEPSEEK_MODEL="deepseek-test-model",
        DEEPSEEK_BASE_URL="https://proxy.example.com/v1",
    )
    gen = app.extensions["lyric_match"].snippets.generators[0]
    assert str(gen._get_client().base_url).rstrip("/") == "https://proxy.example.com/v1"


def test_error_detail_reads_provider_message():
    from lyric_match.llm import error_detail

    class FakeError(Exception):
        body = {"error": {"message": "Model Not Exist\n  ", "type": "invalid_request_error"}}

    class LeakyError(Exception):
        body = {"error": {"message": "bad key sk-abcdef123456 " + "x" * 500}}

    assert error_detail(FakeError("sk-dummy")) == "Model Not Exist"
    assert error_detail(RuntimeError("boom sk-dummy")) == ""
    leaky = error_detail(LeakyError())
    assert "sk-abcdef123456" not in leaky and "[redacted]" in leaky
    assert len(leaky) <= 300
