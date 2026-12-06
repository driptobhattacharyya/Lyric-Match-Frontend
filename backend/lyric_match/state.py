"""Per-app services, stored on ``app.extensions["lyric_match"]``."""

from __future__ import annotations

from dataclasses import dataclass

from .games import GameService
from .leaderboard import LeaderboardStore
from .snippets import SnippetService
from .songs import Catalogue


@dataclass
class AppState:
    catalogue: Catalogue
    snippets: SnippetService
    games: GameService
    leaderboard: LeaderboardStore | None = None
