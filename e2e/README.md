# Lyric Match end-to-end tests

Playwright drives the **real backend** (gunicorn, `FAKE_LLM=1 FAKE_DB=1`: placeholder lyrics, in-memory
leaderboard, no rate limiting) and the **built frontend** (`vite preview`) together, in a mobile
(390x844) and a desktop (1280x800) Chromium project.

## How the answers are known

With `FAKE_LLM` the placeholder lyrics contain the opaque song id. `helpers/oracle.py` loads the backend
catalogue with the same `SECRET_KEY` and prints `songId -> {title, artist, ...}`; `global-setup.ts` runs it
once and the tests look the id up from the lyrics on screen.

## Run locally

Prerequisites: the backend venv (`backend/.venv` with `requirements.txt`), frontend deps
(`cd frontend && bun install`), and Bun.

```sh
cd e2e
bun install
# Use the already installed browser instead of `bunx playwright install chromium`:
PW_CHROMIUM_PATH=/opt/pw-browsers/chromium bunx playwright test
bunx playwright test --project=desktop          # one viewport
bunx playwright test tests/pro.spec.ts          # one file
```

- Ports: backend 5001, frontend 4173 (both must be free; set `E2E_REUSE=1` to reuse servers you started).
- The frontend is built into `e2e/.cache/frontend-dist`, never `frontend/dist`.
- `backend/.venv/bin/{gunicorn,python}` are used when present, otherwise `gunicorn` / `python` from PATH
  (override with `E2E_GUNICORN` / `E2E_PYTHON`).
- The time-up test waits for the real 20 s round timer, so the suite takes about a minute.
- HTML report in CI mode: `CI=1 bunx playwright test` then `bunx playwright show-report`.

## Console / network guard

`helpers/fixtures.ts` fails any test that sees a console error, uncaught page error, failed request or
HTTP status >= 400. Tests that cause those on purpose list them with `expectNoise(/regex/)`.
