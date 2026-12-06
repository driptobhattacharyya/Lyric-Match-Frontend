"""Server-side game state: the stores, and the score-forging attacks from the
security audit (audit-security.md H1-H3, M2), which must now fail."""

import threading

import pytest
from conftest import (
    Clock,
    assert_error,
    check,
    new_game,
    new_round,
    next_round,
    reveal,
    song_of,
    start,
)
from fake_postgrest import FakePostgrest

from lyric_match.games import (
    GameNotFound,
    GameState,
    MemoryGameStore,
    Rules,
    StoreUnavailable,
    parse_game_token,
    parse_round_token,
)
from lyric_match.scoring import game_score
from lyric_match.supabase import PostgrestClient, SupabaseGameStore


def _game(game_id="g" * 24, created_at=0.0):
    return GameState(
        id=game_id,
        secret="s" * 24,
        mode="type",
        packs=[],
        exclude=[],
        rounds_per_game=8,
        hearts=3,
        max_attempts=3,
        created_at=created_at,
    )


# --- tokens ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "token",
    [None, 5, "", "a.b", "x" * 24, "x" * 24 + "." + "y" * 24 + ".z", "x" * 15 + "." + "y" * 24],
)
def test_game_token_format(token):
    with pytest.raises(GameNotFound):
        parse_game_token(token)


@pytest.mark.parametrize(
    "token",
    [None, "", "x" * 24 + ".0", "x" * 24 + ".100." + "n" * 24, "x" * 24 + ".-1." + "n" * 24],
)
def test_round_token_format(token):
    with pytest.raises(GameNotFound):
        parse_round_token(token)


def test_tokens_carry_no_song_data(client, state):
    game, body = start(client)
    song = song_of(state, body["roundToken"])
    for token in (game, body["roundToken"]):
        for value in (song.title, song.artist, song.id):
            assert value not in token


# --- memory store ------------------------------------------------------------------


def test_memory_store_expires_games():
    clock = Clock(0.0)
    store = MemoryGameStore(max_age_seconds=3600, clock=clock)
    store.create(_game(created_at=0.0))
    assert store.load("g" * 24) is not None
    clock.advance(3601)
    assert store.load("g" * 24) is None
    assert len(store) == 0


def test_memory_store_is_bounded():
    clock = Clock(0.0)
    store = MemoryGameStore(max_age_seconds=3600, max_games=3, clock=clock)
    ids = [f"{i:024d}" for i in range(5)]
    for game_id in ids:
        store.create(_game(game_id))
    assert len(store) == 3
    assert store.load(ids[0]) is None and store.load(ids[1]) is None
    assert store.load(ids[4]) is not None


def test_memory_store_prunes_expired_games_on_create():
    clock = Clock(0.0)
    store = MemoryGameStore(max_age_seconds=10, max_games=100, clock=clock)
    for i in range(50):
        store.create(_game(f"{i:024d}", created_at=0.0))
    clock.advance(11)
    store.create(_game("n" * 24, created_at=11.0))
    assert len(store) == 1


def test_memory_store_version_check():
    store = MemoryGameStore(max_age_seconds=3600, clock=lambda: 0.0)
    store.create(_game())
    game, version = store.load("g" * 24)
    game.hearts = 1
    assert store.save(game, version) is True
    assert store.save(game, version) is False  # stale version
    assert store.load("g" * 24)[0].hearts == 1


def test_loaded_state_is_a_copy():
    store = MemoryGameStore(max_age_seconds=3600, clock=lambda: 0.0)
    store.create(_game())
    game, _ = store.load("g" * 24)
    game.hearts = 0  # not saved
    assert store.load("g" * 24)[0].hearts == 3


def test_concurrent_guesses_use_exactly_the_allowed_attempts(app, client, state):
    """Many parallel wrong guesses on one round: only three are counted and
    the round closes once (one heart lost)."""
    token = new_round(client)["roundToken"]
    results, barrier = [], threading.Barrier(12)

    def guess(n):
        barrier.wait()
        with app.test_client() as c:
            response = c.post("/api/rounds/check", json={"roundToken": token, "guess": f"no {n}"})
            results.append((response.status_code, response.json))

    threads = [threading.Thread(target=guess, args=(n,)) for n in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ok = [body for status, body in results if status == 200]
    closed = [body for status, body in results if status == 409]
    assert len(ok) == 3 and len(closed) == 9
    assert sorted(body["attemptsLeft"] for body in ok) == [0, 1, 2]
    assert all(body["error"]["code"] == "round_closed" for body in closed)
    game_id, _, _ = parse_round_token(token)
    assert state.games.read(game_id).hearts == 2


def test_concurrent_rounds_never_exceed_the_game(app, client):
    game = new_game(client)["gameToken"]
    barrier, statuses = threading.Barrier(12), []

    def ask():
        barrier.wait()
        with app.test_client() as c:
            statuses.append(c.post("/api/rounds", json={"gameToken": game}).status_code)

    threads = [threading.Thread(target=ask) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # Each new round closed the previous one as a miss: 3 rounds, then no hearts.
    assert statuses.count(200) == 3 and statuses.count(409) == 9


# --- Supabase store ----------------------------------------------------------------


@pytest.fixture
def db():
    return FakePostgrest()


def _supabase_store(db, clock):
    client = PostgrestClient("https://p.example.supabase.co", "sb_secret_x", transport=db.transport)
    return SupabaseGameStore(client, max_age_seconds=3600, clock=clock)


def test_supabase_store_round_trip_and_versions(db):
    clock = Clock(0.0)
    store = _supabase_store(db, clock)
    store.create(_game())
    game, version = store.load("g" * 24)
    assert version == 0 and game == _game()
    game.hearts = 2
    assert store.save(game, 0) is True
    assert store.save(game, 0) is False
    assert store.load("g" * 24) == (game, 1)
    assert store.load("u" * 24) is None
    clock.advance(3601)
    assert store.load("g" * 24) is None


def test_supabase_store_errors(db):
    store = _supabase_store(db, Clock(0.0))
    db.fail = "network"
    with pytest.raises(StoreUnavailable):
        store.create(_game())
    with pytest.raises(StoreUnavailable):
        store.load("g" * 24)


def test_supabase_store_cleans_up_old_rows(db):
    from datetime import UTC, datetime, timedelta

    clock = Clock(datetime.now(UTC).timestamp())
    store = _supabase_store(db, clock)
    db.games["o" * 24] = {
        "id": "o" * 24,
        "state": _game("o" * 24).to_dict(),
        "version": 0,
        "created_at": (datetime.now(UTC) - timedelta(hours=3)).isoformat(),
    }
    store.create(_game(created_at=clock()))
    assert set(db.games) == {"g" * 24}


def test_full_game_on_supabase_store(make_app, db):
    app = make_app(
        GAME_STORE="supabase",
        SUPABASE_URL="https://p.example.supabase.co",
        SUPABASE_SERVICE_ROLE_KEY="sb_secret_x",
        SUPABASE_TRANSPORT=db.transport,
    )
    client = app.test_client()
    state = app.extensions["lyric_match"]
    game = new_game(client)["gameToken"]
    for i in range(8):
        body = next_round(client, game)
        assert body["index"] == i
        check(client, body["roundToken"], song_of(state, body["roundToken"]).title)
    assert len(db.games) == 1
    assert db.games[game.split(".")[0]]["version"] > 8
    response = client.post("/api/scores", json={"gameToken": game, "name": "Supa"})
    assert response.status_code == 200 and response.json["correct"] == 8
    assert db.scores[0]["rounds"] == 8


def test_game_store_supabase_needs_credentials(make_app):
    with pytest.raises(RuntimeError):
        make_app(GAME_STORE="supabase")
    with pytest.raises(RuntimeError):
        make_app(GAME_STORE="redis")


def test_supabase_game_store_selected(make_app, db):
    app = make_app(
        GAME_STORE="supabase",
        SUPABASE_URL="https://p.example.supabase.co",
        SUPABASE_SERVICE_ROLE_KEY="sb_secret_x",
        SUPABASE_TRANSPORT=db.transport,
    )
    assert isinstance(app.extensions["lyric_match"].games.store, SupabaseGameStore)
    client = app.test_client()
    token = new_round(client)["roundToken"]
    assert reveal(client, token)["heartsLeft"] == 2
    db.fail = "500"
    response = client.post("/api/rounds/reveal", json={"roundToken": token})
    assert_error(response, 503, "internal_error")


# --- the audit's attacks ---------------------------------------------------------


def test_attack_choice_brute_force_gets_one_pick(client, state):
    """H1: trying every option in turn. The first wrong pick closes the round."""
    body = new_round(client, mode="choice")
    song = song_of(state, body["roundToken"])
    wrong = [o for o in body["options"] if o != song.title]
    first = check(client, body["roundToken"], wrong[0])
    assert first["closed"] is True and first["points"] == 0
    for option in [*wrong[1:], song.title]:
        response = client.post(
            "/api/rounds/check", json={"roundToken": body["roundToken"], "guess": option}
        )
        assert_error(response, 409, "round_closed")


def test_attack_type_mode_guess_list_is_capped(client, state):
    """H1: walking a candidate list in type mode. Three tries, then closed."""
    token = new_round(client)["roundToken"]
    title = song_of(state, token).title
    for guess in ("candidate one", "candidate two", "candidate three"):
        check(client, token, guess)
    response = client.post("/api/rounds/check", json={"roundToken": token, "guess": title})
    assert_error(response, 409, "round_closed")


def test_attack_keep_only_good_rounds(client, state):
    """H2: opening rounds and keeping only the ones you know. Skipping a round
    is a miss, the game has eight rounds at most, and its score counts them all."""
    game = new_game(client)["gameToken"]
    played = []
    for _ in range(12):
        response = client.post("/api/rounds", json={"gameToken": game})
        if response.status_code == 409:
            assert response.json["error"]["code"] == "game_over"
            break
        played.append(response.json["roundToken"])
    assert len(played) == 3  # the 2 abandoned rounds and the third cost all hearts
    response = client.post("/api/scores", json={"gameToken": game, "name": "Farmer"})
    assert response.status_code == 200
    assert (response.json["score"], response.json["correct"], response.json["rounds"]) == (0, 0, 3)


def test_attack_resubmitting_a_game(client, state):
    """H2: one game, many leaderboard rows. Only the first submission counts."""
    game = new_game(client)["gameToken"]
    for _ in range(3):
        reveal(client, next_round(client, game)["roundToken"])
    assert client.post("/api/scores", json={"gameToken": game, "name": "One"}).status_code == 200
    for name in ("Two", "Three"):
        response = client.post("/api/scores", json={"gameToken": game, "name": name})
        assert_error(response, 409, "duplicate_game")


def test_attack_submit_half_a_game(client, state):
    """H2: submitting the good start of a game, before it is over."""
    game = new_game(client)["gameToken"]
    rnd = next_round(client, game)
    check(client, rnd["roundToken"], song_of(state, rnd["roundToken"]).title)
    response = client.post("/api/scores", json={"gameToken": game, "name": "Early"})
    assert_error(response, 400, "bad_request")


def test_attack_hint_dodge(client, state):
    """H3: taking hints, then answering with the pre-hint token. The penalty
    is recorded per round on the server, whatever token is used."""
    token = new_round(client)["roundToken"]
    for body in (
        {"kind": "artist"},
        {"kind": "letters", "level": 3},
        {"kind": "letters", "level": 1},
    ):
        response = client.post("/api/rounds/hint", json={"roundToken": token, **body})
        assert response.status_code == 200
        assert "roundToken" not in response.json
    result = check(client, token, song_of(state, token).title)
    assert result["points"] <= 150 - 45 - 20


def test_attack_late_answer(make_app):
    """M2: looking the lyrics up after the timer. A guess more than 2 s past
    the limit is a miss, even if it is right."""
    clock = Clock()
    app = make_app(FAKE_DB=True, CLOCK=clock)
    client = app.test_client()
    state = app.extensions["lyric_match"]
    for mode, limit in (("type", 45), ("choice", 20)):
        token = new_round(client, mode=mode)["roundToken"]
        clock.advance(limit + 2.5)
        result = check(client, token, song_of(state, token).title)
        assert (result["correct"], result["closed"], result["points"]) == (False, True, 0)
    # 600 s late (the audit's example) is no different.
    token = new_round(client)["roundToken"]
    clock.advance(600)
    assert check(client, token, song_of(state, token).title)["points"] == 0


def test_attack_max_score_needs_eight_real_answers(client, state):
    """The best possible game is eight fast correct answers; the server's own
    record decides the total."""
    game = new_game(client)["gameToken"]
    points = []
    for _ in range(8):
        rnd = next_round(client, game)
        points.append(check(client, rnd["roundToken"], song_of(state, rnd["roundToken"]).title))
    response = client.post("/api/scores", json={"gameToken": game, "name": "Fast"})
    expected = game_score((True, p["points"]) for p in points)
    assert response.json["score"] == expected <= 1575


def test_rules_defaults():
    rules = Rules()
    assert (rules.rounds_per_game, rules.hearts, rules.grace_seconds) == (8, 3, 2.0)
    assert rules.max_attempts == {"type": 3, "choice": 1}
