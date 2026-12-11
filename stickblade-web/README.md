# STICKBLADE ARENA — Web Frontend (Next.js)

The polished, Vercel-ready frontend for the Stickblade Arena backend
(`../stickblade/server.py`).

## Pages

| Route | What |
|---|---|
| `/` | Fight page — model dropdowns (+ custom OpenRouter id), sharp-zone picker, canvas replay player, blind voting, mini leaderboard, shareable replay link |
| `/leaderboard` | Full Elo boards with per-weapon tabs: Fencers (tip), Sabreurs (edge), Tricksters (back edge), Brawlers (pommel) |
| `/history` | Recent duels — anonymous until voted, ▶ watch links |
| `/replay?id=…` | Shareable replay page with voting (the viral loop) |

## Run locally

```bash
# 1. start the backend
cd ../stickblade && uvicorn server:app --port 8000

# 2. start the frontend
npm ci
npm run dev          # http://localhost:3000
```

`NEXT_PUBLIC_API_BASE` defaults to empty: the browser uses same-origin `/api/*`.
The Next server proxies to `BACKEND_ORIGIN` (dev default: `http://127.0.0.1:8000`).
Node 22.14+ or Node 24 LTS is required (Next 16). Run `npm test`, `npm run check:player`, and
`npm run build`. For browser regression, install the Python backend and run
`npx playwright install chromium`, build with `BACKEND_ORIGIN=http://127.0.0.1:8000`,
then `npm run test:e2e`. Tests launch disposable backend/frontend servers; no
provider keys are used. Do not have other processes occupying ports 8000/3000.

## Deploy to Vercel (free)

1. Push this folder to a GitHub repo (or import directly).
2. vercel.com → New Project → import the repo.
3. Set one env var:
   `NEXT_PUBLIC_API_BASE = https://<your-space>.hf.space`
4. Deploy. Optionally lock the backend down with
   `CORS_ORIGINS=https://your-app.vercel.app` on the Space.

## Notes

- `public/player.js` is copied from `../stickblade/player.js` — if you change
  the player, copy it again (single source of truth is the backend repo).
- The canvas player is plain vanilla JS wrapped in a React component
  (`components/ReplayPlayer.js`) — no rendering libraries needed.


### Local-only production browser regression

```bash
BACKEND_ORIGIN=http://127.0.0.1:8000 npm run build
PYTHON=../.venv/bin/python npm run test:e2e
```

The Playwright configuration refuses builds pointing API rewrites at a public
backend. It starts disposable local frontend/backend servers itself; ports
3000/8000 must be free. Current evidence is in `../AUDIT_FOLLOWUP.md`, not a
claim that production is running the branch.
