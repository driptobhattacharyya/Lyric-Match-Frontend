"""Refusal / meta-text detection. All lyric-like lines here are invented for the tests."""

import json

import pytest
from conftest import StubGenerator, assert_error, new_round

from lyric_match.llm import DeepSeekGenerator, looks_like_refusal
from lyric_match.snippets import load_cache_file, save_cache_file

TITLE = "Paper Lanterns"

REFUSALS = [
    "Sorry, I can't provide quoted lyrics from that song. I can summarize the passage "
    "or help identify it from a description.",
    "I cannot provide the lyrics to this song because they are copyrighted.",
    "I’m sorry, but I can’t share the lyrics of that track.",
    "As an AI, I don't reproduce song text word for word.",
    "Song lyrics are protected by copyright, so here is a summary instead.",
    "I can help identify the song if you describe a scene from the video.",
    "I'm unable to provide that passage.\nWould you like a short summary?",
    'The lyrics of "Paper Lanterns" describe a night by the river.',
    "I won't quote Paper Lanterns, but it is about a summer festival.",
]

LYRICS = [
    "Sorry for the candle I left in the rain\nSorry for the letters I never sent",
    "I can't stop the river from running to the sea\nCan't stop my heart from running back to thee",
    "You can't share a shadow with the moon tonight\nSo hold my hand until the morning light",
    "Sorry, but the train has left the station\nAnd I am dancing on the empty platform",
    "Paper lanterns floating over the water\nCarry my wishes where the wind goes",
    "We sang the old words we used to know\nHumming through the static on the radio",
    "Tum bin raatein lambi lagti hain\nChaand bhi chupke se roya hai",
]


@pytest.mark.parametrize("text", REFUSALS)
def test_refusals_rejected(text):
    assert looks_like_refusal(text, TITLE)


@pytest.mark.parametrize("text", LYRICS)
def test_lyric_lines_accepted(text):
    assert not looks_like_refusal(text, TITLE)


def test_title_check_needs_both_title_and_lyrics_talk_on_one_line():
    assert not looks_like_refusal("We wrote about lyrics in the sand", TITLE)
    assert not looks_like_refusal("Paper lanterns in the sky\nyour lyrics on my mind", TITLE)
    assert looks_like_refusal("Paper Lanterns lyrics are not available", TITLE)
    # Without a title, only the refusal phrases apply.
    assert not looks_like_refusal("Paper Lanterns lyrics are not available")


# --- in the provider chain and the caches -------------------------------------


class _RecordingStore:
    def __init__(self):
        self.saved = []

    def fetch(self, song):
        return []

    def save(self, song, text, provider):
        self.saved.append((song.id, text, provider))
        return True


@pytest.fixture
def make_db_app_like(make_app):
    """App with the given generators and a store that records what is saved."""

    def _make(generators):
        store = _RecordingStore()
        return make_app(SNIPPET_GENERATOR=generators, SNIPPET_STORE=store), store

    return _make


REFUSAL = (
    "Sorry, I can't provide quoted lyrics from that song. I can summarize the passage "
    "or help identify it from a description."
)


def test_deepseek_refusal_falls_back_to_openai_and_is_never_cached(make_db_app_like, caplog):
    deepseek = StubGenerator(responses=[REFUSAL], name="deepseek")
    openai = StubGenerator(responses=["placeholder from openai\nsecond line"], name="openai")
    app, store = make_db_app_like([deepseek, openai])
    body = new_round(app.test_client())
    assert body["lyrics"] == "placeholder from openai\nsecond line"
    assert deepseek.calls == openai.calls
    assert f"llm_refusal provider=deepseek song_id={deepseek.calls[0]}" in caplog.text
    cached = app.extensions["lyric_match"].snippets.cache.snapshot()
    assert all(REFUSAL not in v for v in cached.values())
    assert [(text, provider) for _, text, provider in store.saved] == [
        ("placeholder from openai\nsecond line", "openai")
    ]


def test_refusals_from_every_provider_mean_no_snippet(make_db_app_like):
    deepseek = StubGenerator(responses=[REFUSAL] * 3, name="deepseek")
    openai = StubGenerator(responses=["I cannot provide those lyrics."] * 3, name="openai")
    app, store = make_db_app_like([deepseek, openai])
    assert_error(app.test_client().post("/api/rounds", json={}), 503, "llm_unavailable")
    assert store.saved == []
    assert app.extensions["lyric_match"].snippets.cache.snapshot() == {}


def test_stored_refusals_are_not_served(tmp_path):
    path = tmp_path / "snippets.json"
    save_cache_file(
        path,
        {
            "Paper Lanterns|The Imaginary Band": [REFUSAL, "placeholder kept\nline two"],
            "Glass Harbour|x": ["The lyrics of Glass Harbour are protected."],
        },
    )
    assert load_cache_file(path) == {
        "Paper Lanterns|The Imaginary Band": ["placeholder kept\nline two"],
        "Glass Harbour|x": [],
    }


def _deepseek_returning(contents):
    """A real DeepSeekGenerator whose SDK client returns the given message contents."""
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        message = type("Msg", (), {"content": contents.pop(0), "reasoning_content": "thinking"})()
        return type("Resp", (), {"choices": [type("Choice", (), {"message": message})()]})()

    gen = DeepSeekGenerator("sk-dummy", "deepseek-test-model", 7)
    completions = type("Completions", (), {"create": staticmethod(create)})()
    gen._client = type("Client", (), {"chat": type("Chat", (), {"completions": completions})()})()
    return gen, calls


@pytest.mark.parametrize("content", [None, "", json.dumps({"lyrics": REFUSAL})])
def test_deepseek_empty_or_refusal_falls_through_and_is_never_cached(make_db_app_like, content):
    deepseek, calls = _deepseek_returning([content] * 3)
    openai = StubGenerator(responses=["placeholder from openai\nsecond line"], name="openai")
    app, store = make_db_app_like([deepseek, openai])
    body = new_round(app.test_client())
    assert body["lyrics"] == "placeholder from openai\nsecond line"
    assert len(calls) == 1
    cached = app.extensions["lyric_match"].snippets.cache.snapshot()
    assert all(REFUSAL not in v for v in cached.values())
    assert [provider for _, _, provider in store.saved] == ["openai"]
