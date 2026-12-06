"""HTTP routes (contract v2: docs/api.md). The answer never leaves the server
before the round closes, and every round is scored from the server's own record
of the game (games.py), never from anything the client sends back."""

from __future__ import annotations

import functools
import logging
import random
import re
from collections.abc import Callable
from datetime import UTC
from typing import Any

from flask import Blueprint, current_app, jsonify, request
from flask_limiter import Limiter

from .errors import (
    bad_request,
    duplicate_game,
    game_over,
    invalid_token,
    leaderboard_unavailable,
    llm_unavailable,
    round_closed,
    state_unavailable,
)
from .games import (
    GameNotFound,
    GameState,
    RoundState,
    StoreConflict,
    StoreUnavailable,
    fingerprint,
    game_token,
    new_id,
    parse_game_token,
    parse_round_token,
    round_token,
    same,
)
from .hints import hide_title, letters_hint, title_mask
from .leaderboard import (
    PERIODS,
    DuplicateGame,
    LeaderboardUnavailable,
    ScoreEntry,
    clean_name,
    is_blocked_name,
    ranked,
    since_for,
)
from .matching import normalize
from .scoring import game_score, round_points
from .songs import Song
from .state import AppState

log = logging.getLogger(__name__)

MODES = ("type", "choice")
MAX_PACKS = 30
MAX_EXCLUDE = 200
MAX_ID_LENGTH = 64
MAX_GUESS_LENGTH = 200
CHOICE_COUNT = 4
MAX_LEADERBOARD_LIMIT = 50
DEFAULT_LEADERBOARD_LIMIT = 20
_ASCII_LIMIT = re.compile(r"[0-9]{1,2}")

_rng = random.SystemRandom()


def _state() -> AppState:
    return current_app.extensions["lyric_match"]


def _json_body(optional: bool = False) -> dict[str, Any]:
    if optional and not request.get_data():
        return {}
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise bad_request("Request body must be a JSON object.")
    return body


def _string_list(body: dict[str, Any], field: str, max_items: int) -> list[str]:
    value = body.get(field, [])
    if value is None:
        return []
    if (
        not isinstance(value, list)
        or len(value) > max_items
        or not all(isinstance(x, str) and 0 < len(x) <= MAX_ID_LENGTH for x in value)
    ):
        raise bad_request(f"{field} must be a list of at most {max_items} ids.")
    return value


def _required_token(body: dict[str, Any], field: str) -> str:
    token = body.get(field)
    if not isinstance(token, str) or not token:
        raise bad_request(f"{field} is required.")
    return token


def _answer(song: Song) -> dict[str, Any]:
    return {
        "songId": song.id,
        "title": song.title,
        "artist": song.artist,
        "year": song.year,
        "film": song.film,
    }


def _song(song_id: str) -> Song:
    song = _state().catalogue.get(song_id)
    if song is None:  # the catalogue changed under a stored game
        raise GameNotFound
    return song


def _require_leaderboard():
    board = _state().leaderboard
    if board is None:
        raise leaderboard_unavailable()
    return board


def _game_errors(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Map game-store exceptions to the API's error envelope."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except GameNotFound:
            raise invalid_token() from None
        except (StoreUnavailable, StoreConflict):
            raise state_unavailable() from None

    return wrapper


def _authorised(game: GameState, secret: str) -> GameState:
    if not same(game.secret, secret):
        raise GameNotFound
    return game


def _round_of(game: GameState, index: int, nonce: str) -> RoundState:
    if index >= len(game.rounds) or not same(game.rounds[index].nonce, nonce):
        raise GameNotFound
    return game.rounds[index]


def _on_round(body: dict[str, Any], change: Callable[[GameState, RoundState], Any]) -> Any:
    """Run ``change`` on the round named by ``body["roundToken"]`` and save."""
    token = _required_token(body, "roundToken")
    game_id, index, nonce = parse_round_token(token)
    return _state().games.mutate(game_id, lambda g: change(g, _round_of(g, index, nonce)))


def _choice_pick(guess: str, options: list[str]) -> str:
    """The offered option the player picked (exact, else same normalised text)."""
    if guess in options:
        return guess
    wanted = normalize(guess)
    for option in options:
        if wanted and normalize(option) == wanted:
            return option
    raise bad_request("guess must be one of the options.")


def create_blueprint(limiter: Limiter) -> Blueprint:
    bp = Blueprint("api", __name__)
    games_limit = limiter.limit(lambda: current_app.config["RATE_LIMIT_GAMES"])
    rounds_limit = limiter.limit(lambda: current_app.config["RATE_LIMIT_ROUNDS"])
    actions_limit = limiter.shared_limit(
        lambda: current_app.config["RATE_LIMIT_ACTIONS"], scope="round-actions"
    )
    scores_limit = limiter.limit(lambda: current_app.config["RATE_LIMIT_SCORES"])
    reads_limit = limiter.shared_limit(
        lambda: current_app.config["RATE_LIMIT_READS"], scope="reads"
    )

    @bp.get("/healthz")
    @limiter.exempt
    def healthz():
        return jsonify({"status": "ok"})

    @bp.get("/api/meta")
    @reads_limit
    def meta():
        state = _state()
        config = current_app.config
        return jsonify(
            {
                "languages": state.catalogue.meta(),
                "leaderboard": state.leaderboard is not None,
                "roundsPerGame": config["ROUNDS_PER_GAME"],
                "roundSeconds": dict(config["ROUND_SECONDS"]),
            }
        )

    @bp.post("/api/games")
    @games_limit
    @_game_errors
    def create_game():
        body = _json_body(optional=True)
        mode = body.get("mode", "type")
        if mode not in MODES:
            raise bad_request('mode must be "type" or "choice".')
        packs = _string_list(body, "packs", MAX_PACKS)
        exclude = _string_list(body, "exclude", MAX_EXCLUDE)

        state = _state()
        if any(state.catalogue.pack(pid) is None for pid in packs):
            raise bad_request("Unknown pack id.")
        pool = state.catalogue.songs_in(packs)
        if not pool:
            if packs:
                raise bad_request("No songs are available in the selected packs yet.")
            log.warning("game_unavailable reason=empty_catalogue")
            raise llm_unavailable()
        per_game = min(int(current_app.config["ROUNDS_PER_GAME"]), len(pool))
        excluded = set(exclude)
        # exclude is ignored if it would leave fewer songs than a game needs.
        fresh = sum(1 for song in pool if song.id not in excluded)
        kept = list(dict.fromkeys(exclude)) if fresh >= per_game else []
        game = state.games.new_game(mode, list(dict.fromkeys(packs)), kept, per_game)
        log.info("game_created mode=%s packs=%d", mode, len(packs))
        return jsonify(
            {
                "gameToken": game_token(game),
                "mode": mode,
                "roundsPerGame": game.rounds_per_game,
                "hearts": game.hearts,
                "maxAttempts": game.max_attempts,
            }
        )

    @bp.post("/api/rounds")
    @rounds_limit
    @_game_errors
    def create_round():
        body = _json_body()
        game_id, secret = parse_game_token(_required_token(body, "gameToken"))
        state = _state()
        service = state.games

        def prepare(game: GameState):
            _authorised(game, secret)
            # Asking for a new round while one is open closes it as a miss.
            if game.open_round is not None:
                game.miss(game.open_round)
            if game.over or len(game.rounds) >= game.rounds_per_game:
                return game_over()
            return game.mode, list(game.packs), set(game.exclude), [r.song_id for r in game.rounds]

        # Held across generation, so one game's rounds can never interleave.
        with service.lock(game_id):
            mode, packs, exclude, used = service.mutate(game_id, prepare)
            index = len(used)
            left = [s for s in state.catalogue.songs_in(packs) if s.id not in set(used)]
            if not left:
                raise game_over()
            fresh = [s for s in left if s.id not in exclude]
            picked = state.snippets.pick_round(fresh or left, fallback=left)
            if picked is None:
                log.warning("round_unavailable")
                raise llm_unavailable()
            song, lyrics = picked
            lyrics = hide_title(lyrics, song.title)  # a quoted title would give it away

            options = None
            if mode == "choice":
                options = state.catalogue.distractor_titles(song, CHOICE_COUNT - 1, _rng)
                options.append(song.title)
                _rng.shuffle(options)
            time_limit = int(current_app.config["ROUND_SECONDS"][mode])

            def commit(game: GameState):
                if game.over or len(game.rounds) != index:
                    return game_over()
                game.rounds.append(
                    RoundState(
                        song_id=song.id,
                        nonce=new_id(),
                        issued_at=service.clock(),
                        time_limit=time_limit,
                        attempts_left=game.max_attempts,
                        options=options,
                    )
                )
                return round_token(game, index), game.max_attempts, game.hearts

            token, attempts, hearts = service.mutate(game_id, commit)

        log.info("round_created song_id=%s mode=%s pack=%s", song.id, mode, song.pack_id)
        return jsonify(
            {
                "roundToken": token,
                "index": index,
                "lyrics": lyrics,
                "mode": mode,
                "language": song.language,
                "packId": song.pack_id,
                "titleLength": len(song.title),
                "titleMask": title_mask(song.title),
                "options": options,
                "timeLimitSeconds": time_limit,
                "attemptsLeft": attempts,
                "heartsLeft": hearts,
            }
        )

    @bp.post("/api/rounds/hint")
    @actions_limit
    @_game_errors
    def hint():
        body = _json_body()
        kind = body.get("kind")
        level = body.get("level", 1)
        if kind not in ("letters", "artist"):
            raise bad_request('kind must be "letters" or "artist".')
        if kind == "letters" and (
            isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= 3
        ):
            raise bad_request("level must be 1, 2 or 3.")

        def record(game: GameState, rnd: RoundState):
            if rnd.closed:
                raise round_closed()
            song = _song(rnd.song_id)
            if kind == "artist":
                rnd.artist = True
                return {"kind": "artist", "artist": song.artist}
            rnd.letters = max(rnd.letters, level)
            return {"kind": "letters", "titleMask": letters_hint(song.title, rnd.nonce, level)}

        return jsonify(_on_round(body, record))

    def _result(game: GameState, rnd: RoundState, song: Song) -> dict[str, Any]:
        return {
            "correct": rnd.correct,
            "closed": rnd.closed,
            "attemptsLeft": rnd.attempts_left,
            "heartsLeft": game.hearts,
            "gameOver": rnd.closed and game.over,
            "points": rnd.points,
            "answer": _answer(song) if rnd.closed else None,
        }

    @bp.post("/api/rounds/check")
    @actions_limit
    @_game_errors
    def check():
        body = _json_body()
        guess = body.get("guess")
        _required_token(body, "roundToken")
        if not isinstance(guess, str) or not guess.strip() or len(guess) > MAX_GUESS_LENGTH:
            raise bad_request(f"guess must be 1-{MAX_GUESS_LENGTH} characters.")
        state = _state()
        rules = state.games.rules

        def judge(game: GameState, rnd: RoundState):
            if rnd.closed:
                raise round_closed()
            song = _song(rnd.song_id)
            elapsed = max(0.0, state.games.clock() - rnd.issued_at)
            if elapsed > rnd.time_limit + rules.grace_seconds:
                # Too late: the round closes as a miss (no attempt is used).
                game.miss(rnd)
                log.info("round_late song_id=%s elapsed=%.1f", song.id, elapsed)
                return _result(game, rnd, song)
            if rnd.options is not None:
                correct = _choice_pick(guess, rnd.options) == song.title
            else:
                correct = state.catalogue.is_correct(guess, song)
            if correct:
                rnd.closed, rnd.correct = True, True
                rnd.points = round_points(elapsed, rnd.time_limit, rnd.letters, rnd.artist)
                log.info("round_correct song_id=%s points=%d", song.id, rnd.points)
            else:
                rnd.attempts_left = max(0, rnd.attempts_left - 1)
                if rnd.attempts_left == 0:
                    game.miss(rnd)
            return _result(game, rnd, song)

        return jsonify(_on_round(body, judge))

    @bp.post("/api/rounds/reveal")
    @actions_limit
    @_game_errors
    def reveal():
        body = _json_body()

        def close(game: GameState, rnd: RoundState):
            song = _song(rnd.song_id)
            game.miss(rnd)  # no second heart for an already closed round
            return {
                "closed": True,
                "heartsLeft": game.hearts,
                "gameOver": game.over,
                "points": rnd.points,
                "answer": _answer(song),
            }

        return jsonify(_on_round(body, close))

    @bp.post("/api/scores")
    @scores_limit
    @_game_errors
    def submit_score():
        body = _json_body()
        board = _require_leaderboard()
        game_id, secret = parse_game_token(_required_token(body, "gameToken"))
        name = clean_name(body.get("name"))
        if name is None:
            raise bad_request(
                "name must be 1-20 characters: letters, digits, spaces, _, - and . only."
            )
        if is_blocked_name(name):
            raise bad_request("Please choose a different name.")
        games = _state().games

        def finish(game: GameState):
            _authorised(game, secret)
            if not game.over:
                raise bad_request("This game is not over yet.")
            if game.submitted:
                raise duplicate_game()
            game.submitted = True
            played = [r for r in game.rounds if r.closed]
            return ScoreEntry(
                name=name,
                mode=game.mode,
                score=game_score((r.correct, r.points) for r in played),
                correct=sum(r.correct for r in played),
                rounds=len(played),
                fingerprint=fingerprint(game.id),
            )

        entry: ScoreEntry = games.mutate(game_id, finish)
        try:
            # Rank counts strictly higher scores, so it is the same before and
            # after this insert; asking first means a failure stores nothing.
            rank = board.rank(entry.mode, entry.score)
            score_id = board.insert(entry)
        except DuplicateGame:
            raise duplicate_game() from None
        except LeaderboardUnavailable:
            # Let the player try again later.
            games.mutate(game_id, lambda g: setattr(g, "submitted", False))
            raise leaderboard_unavailable() from None
        log.info("score_submitted mode=%s score=%d rank=%d", entry.mode, entry.score, rank)
        return jsonify(
            {
                "id": score_id,
                "score": entry.score,
                "correct": entry.correct,
                "rounds": entry.rounds,
                "rank": rank,
            }
        )

    @bp.get("/api/leaderboard")
    @reads_limit
    def leaderboard():
        board = _require_leaderboard()
        mode = request.args.get("mode", "type")
        if mode not in MODES:
            raise bad_request('mode must be "type" or "choice".')
        period = request.args.get("period", "all")
        if period not in PERIODS:
            raise bad_request('period must be "all", "week" or "day".')
        raw_limit = request.args.get("limit", str(DEFAULT_LEADERBOARD_LIMIT))
        # ASCII digits only: "²".isdigit() is true but int("²") fails.
        if not _ASCII_LIMIT.fullmatch(raw_limit) or not 1 <= int(raw_limit) <= (
            MAX_LEADERBOARD_LIMIT
        ):
            raise bad_request(f"limit must be 1 to {MAX_LEADERBOARD_LIMIT}.")
        try:
            rows = board.top(mode, since_for(period), int(raw_limit))
        except LeaderboardUnavailable:
            raise leaderboard_unavailable() from None
        return jsonify(
            {
                "entries": [
                    {
                        "rank": rank,
                        "name": row.name,
                        "score": row.score,
                        "correct": row.correct,
                        "rounds": row.rounds,
                        "createdAt": row.created_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                    for rank, row in ranked(rows)
                ]
            }
        )

    return bp
