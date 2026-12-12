# Lyric Match frontend

React 19 + TypeScript + Vite + Tailwind CSS 4 single-page app, built with Bun and served by a Cloudflare Worker (`wrangler.jsonc`): static assets from `dist/`, plus `worker/index.ts`, which proxies `/api/*` and `/healthz` to the backend (`API_ORIGIN` in `wrangler.jsonc`) so the browser only calls its own origin. See the [root README](../README.md) for the overview and [docs/deploy.md](../docs/deploy.md) for deployment.

- `src/game/` game rules, reducer and progression (XP, badges, daily streak, saved in localStorage).
- `src/lib/api.ts` API client, including cold-start warm-up via `/healthz`.
- `tests/mock-api/server.mjs` standalone mock API for UI work (`node tests/mock-api/server.mjs`, port 5055).

## Commands

```bash
bun install
bun run dev          # Vite dev server on http://localhost:5173
bun run lint
bun test
bun run typecheck
bun run build        # tsc -b && vite build, output in dist/
bun run preview      # build, then wrangler dev
bun run deploy       # build, then wrangler deploy
```

## Configuration

`VITE_API_URL` is the base URL of the backend, without a trailing slash. It is baked in at build time and is public; copy `.env.example` to `.env` to change it locally.

- Unset: `http://localhost:5000` (the Flask dev server, for `bun run dev`).
- Empty (`VITE_API_URL=`): same origin, i.e. relative URLs answered by the Worker proxy. Production builds use this (see `.github/workflows/deploy-frontend.yml`).

Worker settings: the `API_ORIGIN` var in `wrangler.jsonc` (the Render URL) and the optional secret `PROXY_SHARED_SECRET` (`wrangler secret put PROXY_SHARED_SECRET`; must equal the backend's). With the secret set, the Worker sends the visitor's IP (`CF-Connecting-IP`) to the backend for per-IP rate limits. To try the proxy locally: run the backend on port 5000 with `ALLOWED_ORIGINS=http://127.0.0.1:8787`, put `PROXY_SHARED_SECRET=...` in `.dev.vars` (git-ignored), then `VITE_API_URL= bun run build && bunx wrangler dev --var API_ORIGIN:http://127.0.0.1:5000`.
