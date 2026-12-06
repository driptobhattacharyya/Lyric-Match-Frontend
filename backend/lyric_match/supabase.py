"""Minimal Supabase (PostgREST) access over HTTP: snippet store, LLM budget,
leaderboard and (optionally) game state.

Server-side only: it uses the service-role key, which bypasses RLS (both tables
have RLS enabled with no policies, so nothing else can touch them). The key is
never logged or sent to clients. Short timeouts throughout; callers decide how
to degrade on ``DatabaseError``.

Uses ``httpx2`` (the maintained continuation of httpx, already required by the
google-genai and openai SDKs).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime
from typing import Any

import httpx2

from .games import GameNotFound, GameState, StoreUnavailable
from .leaderboard import DuplicateGame, LeaderboardUnavailable, ScoreEntry, ScoreRow
from .llm import clean_snippet
from .songs import Song

log = logging.getLogger(__name__)

SNIPPETS_PER_SONG = 3


class DatabaseError(Exception):
    """Any PostgREST/network failure. The message never contains secrets."""


class Conflict(DatabaseError):
    pass


class PostgrestClient:
    def __init__(
        self,
        url: str,
        service_key: str,
        timeout_seconds: float = 3.0,
        transport: httpx2.BaseTransport | None = None,
    ):
        headers = {"apikey": service_key, "Accept": "application/json"}
        if service_key.startswith("eyJ"):
            # Legacy JWT service_role key; new sb_secret_ keys go in apikey only.
            headers["Authorization"] = f"Bearer {service_key}"
        self._client = httpx2.Client(
            base_url=url.rstrip("/") + "/rest/v1/",
            headers=headers,
            timeout=httpx2.Timeout(timeout_seconds, connect=min(timeout_seconds, 2.0)),
            transport=transport,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: Any = None,
        prefer: str | None = None,
    ) -> Any:
        headers = {"Prefer": prefer} if prefer else None
        try:
            response = self._client.request(method, path, params=params, json=json, headers=headers)
        except httpx2.HTTPError as exc:
            raise DatabaseError(f"{method} {path}: {type(exc).__name__}") from None
        if response.status_code >= 400:
            code = None
            try:
                body = response.json()
                code = body.get("code") if isinstance(body, dict) else None
            except ValueError:
                pass
            if response.status_code == 409 or code == "23505":
                raise Conflict(f"{method} {path}: conflict")
            raise DatabaseError(f"{method} {path}: status {response.status_code} code {code}")
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise DatabaseError(f"{method} {path}: invalid JSON") from None


class SupabaseSnippetStore:
    """Persistent snippet cache (table ``snippets``)."""

    def __init__(self, client: PostgrestClient):
        self._db = client

    def fetch(self, song: Song, limit: int = SNIPPETS_PER_SONG) -> list[str] | None:
        """Stored snippets for ``song``; None if the lookup failed."""
        try:
            rows = self._db.request(
                "GET",
                "snippets",
                params={
                    "select": "lyrics",
                    "song_key": f"eq.{song.cache_key}",
                    "order": "created_at.desc",
                    "limit": str(limit),
                },
            )
        except DatabaseError as exc:
            log.warning("snippet_store_fetch_failed song_id=%s error=%s", song.id, exc)
            return None
        if not isinstance(rows, list):
            return None
        texts = [clean_snippet(r.get("lyrics")) for r in rows if isinstance(r, dict)]
        return [t for t in texts if t]

    def fetch_many(self, songs: list[Song] | tuple[Song, ...]) -> dict[str, list[str]] | None:
        """Stored snippets for several songs in ONE request; None if it failed."""
        if not songs:
            return {}
        keys = list(dict.fromkeys(s.cache_key for s in songs))
        try:
            rows = self._db.request(
                "GET",
                "snippets",
                params={
                    "select": "song_key,lyrics",
                    "song_key": f"in.({','.join(_quote(k) for k in keys)})",
                    "order": "created_at.desc",
                    "limit": str(SNIPPETS_PER_SONG * len(keys)),
                },
            )
        except DatabaseError as exc:
            log.warning("snippet_store_fetch_failed songs=%d error=%s", len(keys), exc)
            return None
        if not isinstance(rows, list):
            return None
        result: dict[str, list[str]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            text = clean_snippet(row.get("lyrics"))
            variants = result.setdefault(str(row.get("song_key")), [])
            if text and len(variants) < SNIPPETS_PER_SONG:
                variants.append(text)
        return result

    def save(self, song: Song, text: str, provider: str) -> bool:
        try:
            self._db.request(
                "POST",
                "snippets",
                params={"on_conflict": "song_key,lyrics_hash"},
                json={
                    "song_key": song.cache_key,
                    "title": song.title,
                    "artist": song.artist,
                    "language": song.language,
                    "pack_id": song.pack_id,
                    "lyrics": text,
                    "provider": provider,
                },
                prefer="resolution=ignore-duplicates,return=minimal",
            )
        except DatabaseError as exc:
            log.warning("snippet_store_save_failed song_id=%s error=%s", song.id, exc)
            return False
        return True


def _quote(value: str) -> str:
    """A PostgREST ``in.(...)`` list item: double-quoted, with \\ and " escaped
    (titles contain commas, brackets and quotes)."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class PersistentBudget:
    """Daily LLM call cap shared by every process, via the atomic
    ``consume_llm_call`` SQL function (an insert ... on conflict do update ...
    where used < limit). Fails closed: if Supabase is unreachable no LLM call is
    made (cached snippets are still served)."""

    DOWN_SECONDS = 30.0

    def __init__(self, client: PostgrestClient, limit: int | None, clock=None):
        self._db = client
        self.limit = limit
        self._clock = clock or time.time
        self._exhausted_day: str | None = None
        self._down_until = 0.0
        self._lock = threading.Lock()

    @staticmethod
    def _today() -> str:
        return datetime.now(UTC).date().isoformat()

    def remaining(self) -> int | None:
        if self.limit is None:
            return None
        with self._lock:
            if self._exhausted_day == self._today() or self._down_until > self._clock():
                return 0
        return max(0, self.limit)  # unknown exactly; "not known to be spent"

    def try_consume(self) -> bool:
        if self.limit is None:
            return True
        if self.limit <= 0 or self.remaining() == 0:
            return False
        try:
            allowed = self._db.request(
                "POST", "rpc/consume_llm_call", json={"p_limit": int(self.limit)}
            )
        except DatabaseError as exc:
            log.warning("llm_budget_unavailable error=%s", exc)
            with self._lock:
                self._down_until = self._clock() + self.DOWN_SECONDS
            return False
        if allowed is True:
            return True
        with self._lock:
            self._exhausted_day = self._today()
        return False


def _parse_time(value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class SupabaseLeaderboard:
    """Leaderboard on table ``scores``; rank via the ``score_rank`` SQL function."""

    def __init__(self, client: PostgrestClient):
        self._db = client

    def insert(self, entry: ScoreEntry) -> str:
        try:
            rows = self._db.request(
                "POST",
                "scores",
                params={"select": "id"},
                json={
                    "name": entry.name,
                    "mode": entry.mode,
                    "score": entry.score,
                    "correct": entry.correct,
                    "rounds": entry.rounds,
                    "fingerprint": entry.fingerprint,
                },
                prefer="return=representation",
            )
        except Conflict:
            raise DuplicateGame from None
        except DatabaseError as exc:
            log.warning("leaderboard_insert_failed error=%s", exc)
            raise LeaderboardUnavailable from None
        try:
            return str(rows[0]["id"])
        except (TypeError, KeyError, IndexError):
            raise LeaderboardUnavailable from None

    def rank(self, mode: str, score: int) -> int:
        try:
            value = self._db.request(
                "POST", "rpc/score_rank", json={"p_mode": mode, "p_score": score}
            )
            return int(value)
        except (DatabaseError, TypeError, ValueError) as exc:
            log.warning("leaderboard_rank_failed error=%s", exc)
            raise LeaderboardUnavailable from None

    def top(self, mode: str, since: datetime | None, limit: int) -> list[ScoreRow]:
        params = {
            "select": "name,score,correct,rounds,created_at",
            "mode": f"eq.{mode}",
            "order": "score.desc,created_at.asc",
            "limit": str(limit),
        }
        if since is not None:
            params["created_at"] = f"gte.{since.astimezone(UTC).isoformat()}"
        try:
            rows = self._db.request("GET", "scores", params=params)
            return [
                ScoreRow(
                    name=str(r["name"]),
                    score=int(r["score"]),
                    correct=int(r["correct"]),
                    rounds=int(r["rounds"]),
                    created_at=_parse_time(r["created_at"]),
                )
                for r in rows
            ]
        except (DatabaseError, TypeError, KeyError, ValueError) as exc:
            log.warning("leaderboard_read_failed error=%s", exc)
            raise LeaderboardUnavailable from None


class SupabaseGameStore:
    """Game state in table ``game_states`` (id, state jsonb, version, created_at),
    with optimistic versioning: a save only lands if the row is still at the
    version that was read. Rows older than twice the game lifetime are deleted
    now and then."""

    CLEANUP_EVERY_SECONDS = 600.0

    def __init__(self, client: PostgrestClient, max_age_seconds: float, clock=None):
        self._db = client
        self._max_age = max_age_seconds
        self._clock = clock or time.time
        self._next_cleanup = 0.0
        self._lock = threading.Lock()

    def _maybe_cleanup(self) -> None:
        now = self._clock()
        with self._lock:
            if now < self._next_cleanup:
                return
            self._next_cleanup = now + self.CLEANUP_EVERY_SECONDS
        cutoff = datetime.fromtimestamp(now - 2 * self._max_age, UTC).isoformat()
        try:
            self._db.request(
                "DELETE",
                "game_states",
                params={"created_at": f"lt.{cutoff}"},
                prefer="return=minimal",
            )
        except DatabaseError as exc:
            log.warning("game_cleanup_failed error=%s", exc)

    def create(self, game: GameState) -> None:
        try:
            self._db.request(
                "POST",
                "game_states",
                json={"id": game.id, "state": game.to_dict()},
                prefer="return=minimal",
            )
        except DatabaseError as exc:
            log.warning("game_create_failed error=%s", exc)
            raise StoreUnavailable from None
        self._maybe_cleanup()

    def load(self, game_id: str) -> tuple[GameState, int] | None:
        try:
            rows = self._db.request(
                "GET",
                "game_states",
                params={"select": "state,version", "id": f"eq.{game_id}", "limit": "1"},
            )
        except DatabaseError as exc:
            log.warning("game_load_failed error=%s", exc)
            raise StoreUnavailable from None
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return None
        try:
            game = GameState.from_dict(rows[0]["state"])
            version = int(rows[0]["version"])
        except (GameNotFound, KeyError, TypeError, ValueError):
            return None
        if game.id != game_id or self._clock() - game.created_at > self._max_age:
            return None
        return game, version

    def save(self, game: GameState, version: int) -> bool:
        try:
            rows = self._db.request(
                "PATCH",
                "game_states",
                params={"id": f"eq.{game.id}", "version": f"eq.{version}", "select": "version"},
                json={"state": game.to_dict(), "version": version + 1},
                prefer="return=representation",
            )
        except DatabaseError as exc:
            log.warning("game_save_failed error=%s", exc)
            raise StoreUnavailable from None
        return isinstance(rows, list) and len(rows) == 1
