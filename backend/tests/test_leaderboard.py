from datetime import UTC, datetime, timedelta

import pytest
from conftest import (
    Clock,
    assert_error,
    check,
    new_game,
    next_round,
    play_game,
    song_of,
)

from lyric_match.games import fingerprint
from lyric_match.leaderboard import (
    MemoryLeaderboard,
    ScoreEntry,
    ScoreRow,
    clean_name,
    is_blocked_name,
    ranked,
)
from lyric_match.scoring import game_score


def finished_game(client, state, results, **body):
    """A game played to its end: ``results`` must end it (8 rounds or 3 misses)."""
    token, outcomes = play_game(client, state, results, **body)
    assert outcomes[-1]["gameOver"] is True
    return token, outcomes


def submit(client, game_token, name="Tester"):
    return client.post("/api/scores", json={"name": name, "gameToken": game_token})


# --- names ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Dripto", "Dripto"),
        ("  a  b  ", "a b"),
        ("x_y-z.1", "x_y-z.1"),
        ("a" * 20, "a" * 20),
        ("a" * 21, None),
        ("", None),
        ("   ", None),
        ("<script>", None),
        ("name!", None),
        ("राम", None),
        (5, None),
        (None, None),
    ],
)
def test_clean_name(raw, expected):
    assert clean_name(raw) == expected


@pytest.mark.parametrize(
    ("name", "blocked"),
    [
        ("fuck", True),
        ("FuCk3r", True),
        ("f.u.c.k", True),
        ("sh1t head", True),
        ("big ass", True),
        ("chutiya", True),
        # Spacing, letter swaps and repeats (security audit L2).
        ("fvck", True),
        ("phuck", True),
        ("a s s", True),
        ("Fuk U", True),
        ("c u n t", True),
        ("fuuuck", True),
        ("assss", True),
        ("n1gga", True),
        ("H1tl3r", True),
        ("Admin", True),
        ("a d m i n", True),
        ("Moderator", True),
        ("Sonu Nigam", False),
        ("As Good", False),
        ("Glass", False),
        ("Swanky", False),
        ("Vikram", False),
        ("Mod Squad", False),
        ("Dripto", False),
        ("Classic Fan", False),
        ("Nazia", False),
        ("Scunthorpe", False),
        ("Cocktail", False),
        ("Pedro", False),
    ],
)
def test_profanity(name, blocked):
    assert is_blocked_name(name) is blocked


# --- submission -----------------------------------------------------------------

EIGHT = [True, True, False, True, True, True, True, True]


def test_submit_scores_with_streak(client, state):
    token, outcomes = finished_game(client, state, EIGHT)
    response = submit(client, token)
    assert response.status_code == 200, response.json
    expected = game_score((o.get("correct", False), o["points"]) for o in outcomes)
    assert response.json["score"] == expected
    assert (response.json["correct"], response.json["rounds"]) == (7, 8)
    assert response.json["rank"] == 1
    assert isinstance(response.json["id"], str)


def test_game_lost_on_hearts_can_be_submitted(client, state):
    token, _ = finished_game(client, state, [True, False, False, False])
    body = submit(client, token).json
    assert (body["correct"], body["rounds"]) == (1, 4)


def test_score_is_computed_on_the_server(client, state):
    token, outcomes = finished_game(client, state, EIGHT)
    response = client.post(
        "/api/scores", json={"name": "Cheat", "gameToken": token, "score": 99999, "rounds": 1}
    )
    assert response.json["score"] == game_score(
        (o.get("correct", False), o["points"]) for o in outcomes
    )


def test_rank_and_ties(client, state):
    board = state.leaderboard
    for i, score in enumerate([500, 300, 300]):
        board.insert(ScoreEntry(f"P{i}", "type", score, 1, 1, f"fp{i}"))
    token, _ = finished_game(client, state, [False, False, False])
    assert submit(client, token).json["rank"] == 4
    entries = client.get("/api/leaderboard").json["entries"]
    assert [(e["rank"], e["score"]) for e in entries] == [(1, 500), (2, 300), (2, 300), (4, 0)]
    assert set(entries[0]) == {"rank", "name", "score", "correct", "rounds", "createdAt"}


def test_duplicate_game(client, state):
    token, _ = finished_game(client, state, [False, False, False])
    assert submit(client, token).status_code == 200
    assert_error(submit(client, token, name="Someone Else"), 409, "duplicate_game")


def test_game_must_be_over(client, state):
    game = new_game(client)["gameToken"]
    assert_error(submit(client, game), 400, "bad_request")
    rnd = next_round(client, game)
    check(client, rnd["roundToken"], song_of(state, rnd["roundToken"]).title)
    assert_error(submit(client, game), 400, "bad_request")
    # Still playable afterwards: the failed submission did not end it.
    assert next_round(client, game)["index"] == 1


def test_rejects_missing_and_invalid_game_tokens(client, state, make_app):
    assert_error(client.post("/api/scores", json={"name": "x"}), 400, "bad_request")
    assert_error(submit(client, "garbage"), 400, "invalid_token")
    rnd = next_round(client, new_game(client)["gameToken"])
    assert_error(submit(client, rnd["roundToken"]), 400, "invalid_token")
    other = make_app(FAKE_DB=True)
    foreign, _ = finished_game(
        other.test_client(), other.extensions["lyric_match"], [False, False, False]
    )
    assert_error(submit(client, foreign), 400, "invalid_token")


@pytest.mark.parametrize("name", ["", "a" * 21, "bad<name>", "fuckface", "f u c k", None])
def test_rejects_bad_names(client, state, name):
    token, _ = finished_game(client, state, [False, False, False])
    assert_error(submit(client, token, name=name), 400, "bad_request")
    assert submit(client, token).status_code == 200  # a bad name does not use up the game


def test_rejects_games_older_than_an_hour(make_app):
    clock = Clock()
    app = make_app(FAKE_DB=True, CLOCK=clock)
    client = app.test_client()
    token, _ = finished_game(client, app.extensions["lyric_match"], [False, False, False])
    clock.advance(3601)
    assert_error(submit(client, token), 400, "invalid_token")


def test_fingerprint_is_per_game(client, state):
    token, _ = finished_game(client, state, [False, False, False])
    submit(client, token)
    game_id = token.split(".")[0]
    assert state.leaderboard._fingerprints == {fingerprint(game_id)}
    assert fingerprint("a" * 24) != fingerprint("b" * 24)


def test_leaderboard_failure_lets_the_player_retry(client, state, monkeypatch):
    from lyric_match.leaderboard import LeaderboardUnavailable

    token, _ = finished_game(client, state, [False, False, False])

    def down(*_args):
        raise LeaderboardUnavailable

    monkeypatch.setattr(state.leaderboard, "insert", down)
    assert_error(submit(client, token), 503, "leaderboard_unavailable")
    monkeypatch.undo()
    assert submit(client, token).status_code == 200


def test_scores_503_without_database(make_app):
    client = make_app().test_client()
    assert_error(
        client.post("/api/scores", json={"name": "x", "gameToken": "a.b"}),
        503,
        "leaderboard_unavailable",
    )
    assert_error(client.get("/api/leaderboard"), 503, "leaderboard_unavailable")


def test_game_playable_without_database(make_app):
    app = make_app()
    client = app.test_client()
    token, outcomes = play_game(client, app.extensions["lyric_match"], [True, False])
    assert outcomes[0]["correct"] is True and outcomes[1]["heartsLeft"] == 2


def test_scores_rate_limited(make_app):
    app = make_app(FAKE_DB=True, RATELIMIT_ENABLED=True)
    client = app.test_client()
    for _ in range(6):
        assert client.post("/api/scores", json={"name": "x"}).status_code == 400
    response = client.post("/api/scores", json={"name": "x"})
    assert_error(response, 429, "rate_limited")


# --- leaderboard GET -------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "mode=hard",
        "period=year",
        "limit=0",
        "limit=51",
        "limit=abc",
        "limit=-1",
        "limit=2.5",
        "limit=%C2%B2",  # superscript two: isdigit() but not int()
        "limit=%D9%A3",  # Arabic-Indic three
        "limit=%EF%BC%95",  # fullwidth five
        "limit=+5",
        "limit=005",
        "limit=",
    ],
)
def test_leaderboard_bad_params(client, query):
    assert_error(client.get(f"/api/leaderboard?{query}"), 400, "bad_request")


def test_leaderboard_defaults_and_limit(client, state):
    for i in range(25):
        state.leaderboard.insert(ScoreEntry(f"P{i}", "type", i, 0, 1, f"f{i}"))
    state.leaderboard.insert(ScoreEntry("C", "choice", 1, 1, 1, "c"))
    assert len(client.get("/api/leaderboard").json["entries"]) == 20
    entries = client.get("/api/leaderboard?mode=type&period=all&limit=3").json["entries"]
    assert [e["name"] for e in entries] == ["P24", "P23", "P22"]
    assert [e["name"] for e in client.get("/api/leaderboard?mode=choice").json["entries"]] == ["C"]


def test_memory_periods():
    board = MemoryLeaderboard()
    board.insert(ScoreEntry("old", "type", 900, 1, 1, "a"))
    board.insert(ScoreEntry("new", "type", 100, 1, 1, "b"))
    # Backdate the first row by eight days.
    row_id, entry, created = board._rows[0]
    board._rows[0] = (row_id, entry, created - timedelta(days=8))
    now = datetime.now(UTC)
    assert [r.name for r in board.top("type", None, 10)] == ["old", "new"]
    assert [r.name for r in board.top("type", now - timedelta(days=7), 10)] == ["new"]


def test_ranked_helper():
    now = datetime.now(UTC)
    rows = [ScoreRow("a", s, 0, 1, now) for s in (10, 10, 5, 1, 1)]
    assert [r for r, _ in ranked(rows)] == [1, 1, 3, 4, 4]
