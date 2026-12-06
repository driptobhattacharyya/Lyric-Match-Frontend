# Lyric Match backend

Flask API that runs games of lyric rounds, checks guesses, scores games and serves the leaderboard. See the [root README](../README.md) for the overview, [docs/api.md](../docs/api.md) for endpoints and [docs/deploy.md](../docs/deploy.md) for deployment.

- `app.py` is the WSGI entry (`gunicorn app:app`); `lyric_match/` holds the code and the song catalogue (`lyric_match/catalog/`, rules in its README).
- `supabase/schema.sql` creates the `snippets`, `scores`, `llm_usage` and `game_states` tables and the `score_rank` / `consume_llm_call` functions (RLS on, no policies, nothing granted to the public roles). Safe to re-run.
- Game state (rounds issued, attempts, hints, hearts, points, submitted) lives on the server (`lyric_match/games.py`): in process memory by default (thread-safe, at most `MAX_GAMES_IN_MEMORY` games, each expiring an hour after it started), or in Supabase with `GAME_STORE=supabase`. A restart with the memory store voids games in progress (`invalid_token`).
- Run on a single worker: rate limits, the snippet cache, the in-memory game store and (without Supabase) the LLM budget live in process memory. The app starts and is fully playable without Supabase; only the leaderboard is then off.

## Commands

```bash
python -m venv .venv && source .venv/bin/activate   # Python 3.13 (.python-version)
pip install -r requirements-dev.txt
cp .env.example .env                                # then set SECRET_KEY, FAKE_LLM=1, FAKE_DB=1 for a keyless run
flask --app app run --port 5000                     # dev server
ruff check . && ruff format --check .
pytest
python scripts/validate_catalog.py                  # check the catalogue packs
python scripts/pregenerate.py --pack hi-indie --limit 50 --variants 2 --max-calls 100
```

`pregenerate.py` fills the snippet cache ahead of time (local file `data/snippets.json`, and Supabase if configured; `--no-supabase` to skip). It refuses to run with `FAKE_LLM` set.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `SECRET_KEY` | none | Key material for the opaque song ids. Required in production. |
| `GEMINI_API_KEY` | none | Primary LLM provider. |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Gemini model name. |
| `OPENAI_API_KEY` | none | Fallback LLM provider. |
| `OPENAI_MODEL` | `gpt-5.4-mini` | OpenAI model name. |
| `OPENAI_REASONING_EFFORT` | `low` | Sent to OpenAI; empty to omit. |
| `SUPABASE_URL` | none | Project URL (optional: leaderboard and snippet cache). |
| `SUPABASE_SERVICE_ROLE_KEY` | none | Server-only key for Supabase. |
| `ALLOWED_ORIGINS` | `http://localhost:5173` | Comma-separated CORS allowlist. Must be set in production (startup fails on the default). |
| `GAME_STORE` | `memory` | `memory` or `supabase` (table `game_states`, needs the Supabase variables). |
| `MAX_GAMES_IN_MEMORY` | `10000` | Cap on games kept by the memory store; the oldest are evicted first. |
| `PROXY_HOPS` | `1` on Render, else `0` | Trusted proxies that append the client to `X-Forwarded-For` (Render: 1). `0` ignores the header. |
| `CLIENT_IP_HEADER` | none | A single-value client IP header set by a trusted edge (e.g. `CF-Connecting-IP`), used instead of `X-Forwarded-For`. Only set it if the edge always overwrites it. |
| `MAX_LLM_CALLS_PER_DAY` | `200` | Global LLM call cap per UTC day, then cached snippets only. |
| `FAKE_LLM` | `0` | `1` = deterministic placeholder lyrics, no LLM calls. |
| `FAKE_DB` | `0` | `1` = in-memory leaderboard, Supabase never called. |
| `SNIPPET_CACHE_PATH` | `data/snippets.json` | Optional pre-generated snippet file. |
| `RATELIMIT_ENABLED` | `1` | `0` disables rate limiting (local use). |
| `RATE_LIMIT_GAMES` / `_ROUNDS` / `_ACTIONS` / `_SCORES` / `_READS` | `10 per minute;200 per day` / `20 per minute;300 per day` / `60 per minute` / `6 per minute;60 per day` / `60 per minute` | Per-client-IP limits (IPv6 grouped by /64). |

Further tunables (timeouts, `CACHE_HIT_PROBABILITY`, `CATALOG_DIR`, game rules) are in `lyric_match/config.py`.

API responses carry `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, `Cache-Control: no-store` and a deny-all `Content-Security-Policy` (plus HSTS in production).
