from __future__ import annotations

from pathlib import Path

import pytest

from lyric_match import create_app

FIXTURE_CATALOG = Path(__file__).parent / "fixtures" / "catalog"


class StubGenerator:
    """Records calls; returns placeholder text (or the queued responses)."""

    uses_quota = True

    def __init__(self, responses=None, available=True, name="stub"):
        self.available = available
        self.name = name
        self.calls: list[str] = []
        self.songs = []
        self._responses = list(responses or [])

    def generate(self, song, timeout=None):
        self.calls.append(song.id)
        self.songs.append(song)
        if self._responses:
            response = self._responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response
        n = len(self.calls)
        return f"placeholder line A, call {n}\nplaceholder line B, call {n}"


BASE_CONFIG = {
    "TESTING": True,
    "SECRET_KEY": "test-secret-key",
    "IS_PRODUCTION": False,
    "FAKE_LLM": False,
    "FAKE_DB": False,
    "GEMINI_API_KEY": None,
    "OPENAI_API_KEY": None,
    "SUPABASE_URL": None,
    "SUPABASE_SERVICE_ROLE_KEY": None,
    "CATALOG_DIR": str(FIXTURE_CATALOG),
    "ALLOWED_ORIGINS": ["https://lyricmatch.example.com"],
    "RATELIMIT_ENABLED": False,
    "SNIPPET_CACHE_PATH": None,
    "MAX_LLM_CALLS_PER_DAY": 200,
}


@pytest.fixture
def make_app():
    def _make(**overrides):
        config = {**BASE_CONFIG, "SNIPPET_GENERATOR": StubGenerator(), **overrides}
        return create_app(config)

    return _make


@pytest.fixture
def app(make_app):
    return make_app(FAKE_DB=True)


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def state(app):
    return app.extensions["lyric_match"]


class Clock:
    """Settable clock for the CLOCK test hook (game expiry, timers)."""

    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def new_game(client, **body):
    response = client.post("/api/games", json=body)
    assert response.status_code == 200, response.json
    return response.json


def next_round(client, game_token):
    response = client.post("/api/rounds", json={"gameToken": game_token})
    assert response.status_code == 200, response.json
    return response.json


def start(client, **body):
    """A new game and its first round: (gameToken, round body)."""
    game = new_game(client, **body)
    return game["gameToken"], next_round(client, game["gameToken"])


def first_round(client, **body):
    """The raw response for the first round of a new game (for error checks)."""
    game = new_game(client, **body)
    return client.post("/api/rounds", json={"gameToken": game["gameToken"]})


def new_round(client, **body):
    """The first round of a new game created with ``body``."""
    return start(client, **body)[1]


def song_of(app_or_state, round_token):
    """The catalogue song behind a round token (test oracle; reads server state)."""
    from lyric_match.games import parse_round_token

    state = getattr(app_or_state, "extensions", None)
    state = state["lyric_match"] if state is not None else app_or_state
    game_id, index, _ = parse_round_token(round_token)
    return state.catalogue.get(state.games.read(game_id).rounds[index].song_id)


def check(client, token, guess):
    response = client.post("/api/rounds/check", json={"roundToken": token, "guess": guess})
    assert response.status_code == 200, response.json
    return response.json


def reveal(client, token):
    response = client.post("/api/rounds/reveal", json={"roundToken": token})
    assert response.status_code == 200, response.json
    return response.json


def play_game(client, state, results, **body):
    """Play a whole game: True = correct guess, False = reveal (a miss).
    Returns (gameToken, list of check/reveal bodies)."""
    game = new_game(client, **body)
    token, outcomes = game["gameToken"], []
    for correct in results:
        rnd = next_round(client, token)
        song = song_of(state, rnd["roundToken"])
        if correct:
            outcomes.append(check(client, rnd["roundToken"], song.title))
        else:
            outcomes.append(reveal(client, rnd["roundToken"]))
    return token, outcomes


def assert_error(response, status, code):
    assert response.status_code == status, response.json
    assert set(response.json) == {"error"}
    assert response.json["error"]["code"] == code
    assert isinstance(response.json["error"]["message"], str)
