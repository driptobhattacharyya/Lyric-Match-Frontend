"""Server-side game state (API contract v2, docs/api.md).

A game fixes its mode, packs and exclude list; rounds are issued strictly in
order, and every attempt, hint, miss and point is recorded here, so nothing a
client sends can change how a round is scored: old tokens, extra guesses,
replayed hints or late answers all hit the same record.

State lives in a ``GameStore``. ``MemoryGameStore`` (the default) keeps it in
process memory: thread-safe, bounded and expiring. ``SupabaseGameStore``
(``GAME_STORE=supabase``) keeps it in the ``game_states`` table with optimistic
versioning. Either way ``GameService`` serialises the operations on one game
inside the process with a per-game lock.

Tokens are opaque: ``gameToken = <game id>.<game secret>`` and
``roundToken = <game id>.<index>.<round nonce>``. They carry no song data.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

log = logging.getLogger(__name__)

_ID = r"[A-Za-z0-9_-]{16,64}"
_GAME_TOKEN = re.compile(rf"^({_ID})\.({_ID})$")
_ROUND_TOKEN = re.compile(rf"^({_ID})\.([0-9]{{1,2}})\.({_ID})$")
MAX_TOKEN_LENGTH = 200


class GameNotFound(Exception):
    """Unknown, malformed or expired game or round token."""


class StoreUnavailable(Exception):
    """The game store could not be read or written."""


class StoreConflict(Exception):
    """Another process changed the game in between (Supabase store only)."""


@dataclass
class RoundState:
    song_id: str
    nonce: str
    issued_at: float
    time_limit: int
    attempts_left: int
    options: list[str] | None = None
    letters: int = 0
    artist: bool = False
    closed: bool = False
    correct: bool = False
    points: int = 0

    def close_as_miss(self) -> bool:
        """Close an open round as a miss; True if it was open."""
        if self.closed:
            return False
        self.closed, self.correct, self.points = True, False, 0
        return True


@dataclass
class GameState:
    id: str
    secret: str
    mode: str
    packs: list[str]
    exclude: list[str]
    rounds_per_game: int
    hearts: int
    max_attempts: int
    created_at: float
    rounds: list[RoundState] = field(default_factory=list)
    submitted: bool = False

    @property
    def over(self) -> bool:
        return self.hearts <= 0 or (
            len(self.rounds) >= self.rounds_per_game and all(r.closed for r in self.rounds)
        )

    @property
    def open_round(self) -> RoundState | None:
        last = self.rounds[-1] if self.rounds else None
        return last if last is not None and not last.closed else None

    def miss(self, rnd: RoundState) -> None:
        """Close ``rnd`` as a miss; an open round costs a heart."""
        if rnd.close_as_miss():
            self.hearts = max(0, self.hearts - 1)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GameState:
        try:
            rounds = [RoundState(**r) for r in data["rounds"]]
            return cls(**{**data, "rounds": rounds})
        except (KeyError, TypeError) as exc:
            raise GameNotFound from exc


def new_id() -> str:
    return secrets.token_urlsafe(18)  # 24 characters of [A-Za-z0-9_-]


def game_token(game: GameState) -> str:
    return f"{game.id}.{game.secret}"


def round_token(game: GameState, index: int) -> str:
    return f"{game.id}.{index}.{game.rounds[index].nonce}"


def parse_game_token(token: object) -> tuple[str, str]:
    if not isinstance(token, str) or len(token) > MAX_TOKEN_LENGTH:
        raise GameNotFound
    match = _GAME_TOKEN.match(token)
    if not match:
        raise GameNotFound
    return match.group(1), match.group(2)


def parse_round_token(token: object) -> tuple[str, int, str]:
    if not isinstance(token, str) or len(token) > MAX_TOKEN_LENGTH:
        raise GameNotFound
    match = _ROUND_TOKEN.match(token)
    if not match:
        raise GameNotFound
    return match.group(1), int(match.group(2)), match.group(3)


def fingerprint(game_id: str) -> str:
    """Leaderboard uniqueness key: one row per game."""
    return hashlib.sha256(f"game|{game_id}".encode()).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# --- stores ----------------------------------------------------------------------


class GameStore(Protocol):
    def create(self, game: GameState) -> None: ...

    def load(self, game_id: str) -> tuple[GameState, int] | None:
        """The game and its version, or None if unknown or expired."""
        ...

    def save(self, game: GameState, version: int) -> bool:
        """Write ``game`` if it is still at ``version``; False on a conflict."""
        ...


class MemoryGameStore:
    """Games in process memory, oldest first. Games expire ``max_age_seconds``
    after they started and at most ``max_games`` are kept (the oldest are
    evicted first), so memory stays bounded whatever clients do."""

    def __init__(
        self,
        max_age_seconds: float,
        max_games: int = 10_000,
        clock: Callable[[], float] = time.time,
    ):
        self._max_age = max_age_seconds
        self._max = max(1, max_games)
        self._clock = clock
        self._games: OrderedDict[str, tuple[int, dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._games)

    def _expired(self, data: dict[str, Any], now: float) -> bool:
        return now - float(data["created_at"]) > self._max_age

    def _prune(self, now: float) -> None:
        while self._games:
            key, (_, data) = next(iter(self._games.items()))
            if not self._expired(data, now) and len(self._games) < self._max:
                break
            self._games.pop(key)

    def create(self, game: GameState) -> None:
        with self._lock:
            self._prune(self._clock())
            self._games[game.id] = (0, game.to_dict())

    def load(self, game_id: str) -> tuple[GameState, int] | None:
        with self._lock:
            item = self._games.get(game_id)
            if item is None:
                return None
            version, data = item
            if self._expired(data, self._clock()):
                self._games.pop(game_id, None)
                return None
        return GameState.from_dict(data), version

    def save(self, game: GameState, version: int) -> bool:
        with self._lock:
            item = self._games.get(game.id)
            if item is None or item[0] != version:
                return False
            self._games[game.id] = (version + 1, game.to_dict())
            return True


# --- service ---------------------------------------------------------------------


class _Lock:
    __slots__ = ("lock", "__weakref__")

    def __init__(self) -> None:
        self.lock = threading.RLock()

    def __enter__(self) -> _Lock:
        self.lock.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.lock.release()


class GameLocks:
    """One (re-entrant) lock per game id, alive only while someone holds it."""

    def __init__(self) -> None:
        self._locks: weakref.WeakValueDictionary[str, _Lock] = weakref.WeakValueDictionary()
        self._guard = threading.Lock()

    def get(self, game_id: str) -> _Lock:
        with self._guard:
            lock = self._locks.get(game_id)
            if lock is None:
                lock = self._locks[game_id] = _Lock()
            return lock


@dataclass(frozen=True)
class Rules:
    rounds_per_game: int = 8
    hearts: int = 3
    max_attempts: dict[str, int] = field(default_factory=lambda: {"type": 3, "choice": 1})
    round_seconds: dict[str, int] = field(default_factory=lambda: {"type": 45, "choice": 20})
    grace_seconds: float = 2.0
    max_age_seconds: float = 3600.0


class GameService:
    """Loads, changes and saves one game at a time (per-game lock in this
    process, version check in the store)."""

    MAX_CONFLICT_RETRIES = 3

    def __init__(
        self, store: GameStore, rules: Rules, clock: Callable[[], float] = time.time
    ) -> None:
        self.store = store
        self.rules = rules
        self.clock = clock
        self.locks = GameLocks()

    def new_game(self, mode: str, packs: Sequence[str], exclude: Sequence[str], rounds: int):
        game = GameState(
            id=new_id(),
            secret=new_id(),
            mode=mode,
            packs=list(packs),
            exclude=list(exclude),
            rounds_per_game=rounds,
            hearts=self.rules.hearts,
            max_attempts=self.rules.max_attempts[mode],
            created_at=self.clock(),
        )
        self.store.create(game)
        return game

    def _load(self, game_id: str) -> tuple[GameState, int]:
        loaded = self.store.load(game_id)
        if loaded is None:
            raise GameNotFound
        game, version = loaded
        if self.clock() - game.created_at > self.rules.max_age_seconds:
            raise GameNotFound
        return loaded

    def read(self, game_id: str) -> GameState:
        return self._load(game_id)[0]

    def mutate(self, game_id: str, change: Callable[[GameState], Any]) -> Any:
        """Apply ``change`` to the stored game and save it. ``change`` may
        return an exception instance: it is raised after the save, so a state
        change (e.g. "the open round closed as a miss") is kept even though the
        request then fails (e.g. ``game_over``)."""
        with self.locks.get(game_id):
            for _ in range(self.MAX_CONFLICT_RETRIES):
                game, version = self._load(game_id)
                result = change(game)
                if self.store.save(game, version):
                    break
            else:
                raise StoreConflict
        if isinstance(result, Exception):
            raise result
        return result

    def lock(self, game_id: str) -> _Lock:
        """The game's lock; hold it with ``with`` (re-entrant)."""
        return self.locks.get(game_id)
