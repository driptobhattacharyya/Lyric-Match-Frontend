"""Leaderboard: name rules and the stores.

``MemoryLeaderboard`` is used in tests and with FAKE_DB=1; production uses
``supabase.SupabaseLeaderboard``. Both raise ``DuplicateGame`` when the same
game is submitted twice (its fingerprint is unique) and
``LeaderboardUnavailable`` on storage errors.
"""

from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

NAME_MAX = 20
_NAME = re.compile(r"^[A-Za-z0-9 _.\-]+$")
PERIODS = {"all": None, "week": timedelta(days=7), "day": timedelta(days=1)}

# Small built-in blocklist (English and romanised Hindi). A name is folded
# first: look-alike digits mapped to letters, v->u and ph->f, then checked with
# spaces/punctuation removed and with repeated letters collapsed, so "f.u.c.k",
# "fvck", "phuck", "fuuuck" and "a s s" are all caught.
_BLOCKED_SUBSTRINGS = (
    "fuck", "fuk", "shit", "nigg", "faggot", "bitch", "whore", "slut", "rapist", "hitler",
    "asshole", "dickhead", "motherf", "chutiya", "chutia", "madarchod", "bhenchod",
    "behenchod", "benchod", "bhosd", "gandu", "lavde", "lawda",
)  # fmt: skip
_BLOCKED_WORDS = {
    "ass", "cum", "tit", "tits", "dick", "cock", "porn", "sex", "fag", "cunt", "nazi",
    "wank", "twat", "pedo", "randi", "gaand", "lauda", "kutta", "kamina", "harami", "nazis",
    "fags", "cunts",
}  # fmt: skip
# Names that could pass for the game itself or its staff.
_RESERVED = ("admin", "administrator", "moderator", "mod", "staff", "system", "official")
_RESERVED_PREFIXES = ("admin", "moderator", "lyricmatch", "official")
_LEET = str.maketrans(
    {"0": "o", "1": "i", "2": "z", "3": "e", "4": "a", "5": "s", "6": "g", "7": "t", "8": "b",
     "9": "g"}
)  # fmt: skip


def _stretchy(word: str) -> str:
    """Regex for ``word`` with any letter repeated ("fuck" -> "f+u+c+k+"; a
    doubled letter stays at least doubled: "ass" -> "a+s{2,}")."""
    return "".join(
        re.escape(m.group(1)) + ("+" if len(m.group(0)) == 1 else f"{{{len(m.group(0))},}}")
        for m in re.finditer(r"(.)\1*", word)
    )


_BLOCKED_SUBSTRING_RE = re.compile("|".join(_stretchy(w) for w in _BLOCKED_SUBSTRINGS))
_BLOCKED_WORD_RE = re.compile("|".join(_stretchy(w) for w in sorted(_BLOCKED_WORDS)))


class DuplicateGame(Exception):
    pass


class LeaderboardUnavailable(Exception):
    pass


def clean_name(raw: object) -> str | None:
    """Trimmed name if it follows the rules, else None."""
    if not isinstance(raw, str):
        return None
    name = " ".join(raw.split())
    if not 1 <= len(name) <= NAME_MAX or not _NAME.match(name):
        return None
    return name


def _fold(text: str) -> str:
    return text.casefold().translate(_LEET).replace("ph", "f").replace("v", "u")


def is_blocked_name(name: str) -> bool:
    """Offensive or reserved, also after undoing letter swaps, spacing and repeats."""
    plain = name.casefold().translate(_LEET)
    folded = _fold(name)
    words = {w for text in (plain, folded) for w in re.split(r"[^a-z]+", text) if w}
    # Spaced-out letters ("a s s", "n a z i") squash into one word.
    squashed = {re.sub(r"[^a-z]", "", text) for text in (plain, folded)}
    if any(_BLOCKED_SUBSTRING_RE.search(s) for s in squashed):
        return True
    if any(_BLOCKED_WORD_RE.fullmatch(w) for w in words | squashed):
        return True
    return any(s in _RESERVED or s.startswith(_RESERVED_PREFIXES) for s in squashed)


@dataclass(frozen=True)
class ScoreEntry:
    name: str
    mode: str
    score: int
    correct: int
    rounds: int
    fingerprint: str


@dataclass(frozen=True)
class ScoreRow:
    name: str
    score: int
    correct: int
    rounds: int
    created_at: datetime


class LeaderboardStore(Protocol):
    def insert(self, entry: ScoreEntry) -> str: ...

    def rank(self, mode: str, score: int) -> int: ...

    def top(self, mode: str, since: datetime | None, limit: int) -> list[ScoreRow]: ...


def ranked(rows: list[ScoreRow]) -> list[tuple[int, ScoreRow]]:
    """Competition ranking ("1, 2, 2, 4"); rows must be sorted by score desc."""
    result: list[tuple[int, ScoreRow]] = []
    for index, row in enumerate(rows):
        if result and result[-1][1].score == row.score:
            result.append((result[-1][0], row))
        else:
            result.append((index + 1, row))
    return result


def since_for(period: str, now: datetime | None = None) -> datetime | None:
    delta = PERIODS[period]
    return None if delta is None else (now or datetime.now(UTC)) - delta


class MemoryLeaderboard:
    def __init__(self) -> None:
        self._rows: list[tuple[str, ScoreEntry, datetime]] = []
        self._fingerprints: set[str] = set()
        self._lock = threading.Lock()

    def insert(self, entry: ScoreEntry) -> str:
        with self._lock:
            if entry.fingerprint in self._fingerprints:
                raise DuplicateGame
            self._fingerprints.add(entry.fingerprint)
            row_id = str(uuid.uuid4())
            self._rows.append((row_id, entry, datetime.now(UTC)))
            return row_id

    def rank(self, mode: str, score: int) -> int:
        with self._lock:
            return 1 + sum(1 for _, e, _ in self._rows if e.mode == mode and e.score > score)

    def top(self, mode: str, since: datetime | None, limit: int) -> list[ScoreRow]:
        with self._lock:
            rows = [
                (e, created)
                for _, e, created in self._rows
                if e.mode == mode and (since is None or created >= since)
            ]
        rows.sort(key=lambda r: (-r[0].score, r[1]))
        return [ScoreRow(e.name, e.score, e.correct, e.rounds, c) for e, c in rows[:limit]]
