# Lyric Match API

All bodies are JSON. Errors use one envelope with a proper 4xx/5xx status:

```json
{"error": {"code": "bad_request", "message": "Safe human-readable text"}}
```

Codes: `bad_request`, `invalid_token` (also expired), `rate_limited` (429), `llm_unavailable` (503),
`leaderboard_unavailable` (503), `duplicate_game` (409), `game_over` (409), `round_closed` (409),
`not_found`, `internal_error`.

The answer to a round is never sent to the client before the round ends.

## GET /healthz

`{"status": "ok"}`. Cheap, no LLM or database call.

All API responses carry `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
`X-Frame-Options: DENY` and `Cache-Control: no-store`. Used for cold-start warm-up and the Render health check.

## GET /api/meta

```json
{
  "languages": [
    {"id": "en", "name": "English", "packs": [{"id": "en-pop-2010s", "name": "Pop: 2010s to now", "count": 160}]},
    {"id": "hi", "name": "Hindi", "packs": [{"id": "hi-bollywood-90s", "name": "Bollywood: 90s", "count": 160}]}
  ],
  "leaderboard": true,
  "roundsPerGame": 8,
  "roundSeconds": {"type": 45, "choice": 20}
}
```

`leaderboard` is false when no database is configured; the game is fully playable without it.

## POST /api/games

Starts a game. Every round and every score belongs to exactly one game.

Request (every field optional): `{"mode": "type", "packs": ["en-pop-2010s"], "exclude": ["<songId>"]}`

- `mode`: `type` (default) or `choice`. Fixed for the whole game.
- `packs`: pack ids, at most 30. Missing or empty means all packs. Unknown ids are a `bad_request`.
- `exclude`: song ids the player has seen recently (client-side history), at most 200. Ignored if it
  would leave fewer songs than `roundsPerGame`.

Response:

```json
{"gameToken": "…", "mode": "type", "roundsPerGame": 8, "hearts": 3, "maxAttempts": 3}
```

`maxAttempts` is 1 in choice mode and 3 in type mode.

## POST /api/rounds

Request: `{"gameToken": "…"}`. Issues the next round of that game. Songs never repeat within a game.

Response:

```json
{
  "roundToken": "…",
  "index": 0,
  "lyrics": "two to four lines, always in Latin script",
  "mode": "type",
  "language": "en",
  "packId": "en-pop-2010s",
  "titleLength": 12,
  "titleMask": "_____ __ ___",
  "options": null,
  "timeLimitSeconds": 45,
  "attemptsLeft": 3,
  "heartsLeft": 3
}
```

`titleMask` is the title with letters and digits replaced by `_`; spaces and punctuation are kept.
Where the lyrics quote the title (four letters or more), it is blanked out the same way.
`options` is an array of four distinct titles (the right one included, distractors from the same
pack first, then the same language) in choice mode, otherwise null.

The server issues rounds strictly in order. Asking for a new round while the previous one is still
open closes the previous one as a miss. After `roundsPerGame` rounds, or once the game has no hearts
left, this returns `game_over` (409).

## POST /api/rounds/hint

Request: `{"roundToken": "…", "kind": "letters", "level": 2}` or `{"roundToken": "…", "kind": "artist"}`.

Response: `{"kind": "letters", "titleMask": "S____ I_ O__"}` or `{"kind": "artist", "artist": "…"}`.

Letter hints have levels 1 to 3; each level reveals a superset of the previous one. Hints used are
recorded **on the server** per round, so old tokens cannot dodge the penalty. A hint on a closed
round is a `round_closed` (409).

## POST /api/rounds/check

Request: `{"roundToken": "…", "guess": "shake it off"}` (guess is 1 to 200 characters and not blank).

Response:

```json
{
  "correct": false,
  "closed": false,
  "attemptsLeft": 2,
  "heartsLeft": 3,
  "gameOver": false,
  "points": 0,
  "answer": null
}
```

- A wrong guess uses one attempt. When the attempts run out the round closes as a miss: `closed` is
  true, a heart is lost and `answer` is filled in. In choice mode there is one attempt, so a wrong
  pick closes the round immediately.
- A right guess closes the round: `correct` and `closed` are true, `points` holds the base points and
  `answer` is filled in.
- A guess that arrives more than 2 seconds after the round's time limit closes the round as a miss.
- `gameOver` is true when no hearts are left or that was the last round.
- `answer` is `{"songId", "title", "artist", "year", "film"}` (`film` is null outside Hindi film packs).
- A check on a closed round is a `round_closed` (409).

## POST /api/rounds/reveal

Request: `{"roundToken": "…"}`. Closes an open round as a miss (time up or skip) and costs a heart.

Response: `{"closed": true, "heartsLeft": 2, "gameOver": false, "points": 0, "answer": {…}}`.
Revealing an already closed round returns the same shape without costing another heart.

## Scoring

The server computes and records the base points of each round:

- Miss: 0.
- Correct: `100 + speedBonus - hintPenalty`, never below 10.
- `speedBonus = round(50 * max(0, 1 - elapsed / timeLimitSeconds))`, with `elapsed` measured by the
  server from when the round was issued.
- `hintPenalty = 15 * highestLetterLevel + (20 if the artist hint was used)`.

A game's score applies a streak multiplier to the base points, in play order: the n-th consecutive
correct round is multiplied by `min(1.5, 1 + 0.1 * (n - 1))`, rounded half up. A miss resets the streak.
Both sides compute this in exact integers, never floats (`105 * 1.3` must give 137):
`points = (base * (10 + k) + 5) // 10` with `k = min(5, n - 1)`.
The client shows this as it goes; the server computes the official total from its own records.

## POST /api/scores

Request: `{"gameToken": "…", "name": "Dripto"}`.

- The game must be over (all rounds played or no hearts left) and not submitted before; otherwise
  `bad_request` or `duplicate_game` (409).
- The game must have started within the last hour.
- `name`: trimmed and inner runs of whitespace collapsed to one space, then 1 to 20 characters;
  ASCII letters `A-Z a-z`, digits, spaces, `_`, `-` and `.` only. Offensive names (also after
  undoing common letter swaps, spacing and repeated letters) are a `bad_request`.

Response: `{"id": "…", "score": 874, "correct": 6, "rounds": 8, "rank": 12}`.

## Server-side game state

Game and round state (rounds issued, attempts, hints, misses, points, submitted) lives in process
memory by default (bounded, games expire an hour after they started), or in Supabase with
`GAME_STORE=supabase`. With the memory store a server restart voids games in progress
(`invalid_token`). Without Supabase the game is fully playable and only the leaderboard is disabled.

## GET /api/leaderboard?mode=type&period=all&limit=20

`mode` is `type` or `choice`. `period` is `all`, `week` or `day`. `limit` is 1 to 50.

```json
{"entries": [{"rank": 1, "name": "Dripto", "score": 1104, "correct": 8, "rounds": 8, "createdAt": "2026-11-15T14:00:00Z"}]}
```

Entries are sorted by score (ties: earliest first) with competition ranks ("1, 2, 2, 4"). The `rank`
returned by `POST /api/scores` is 1 + the number of strictly higher scores in that mode. Invalid
`mode`, `period` or `limit` (including non-ASCII digits) is a `bad_request`.
