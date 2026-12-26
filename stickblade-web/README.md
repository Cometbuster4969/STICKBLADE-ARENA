# STICKBLADE ARENA — Web frontend

Next.js 16 / React 19 interface for the [Python backend](../stickblade/README.md).
Use **Node 22.22.2+ (22.x) or Node 24.x**, matching `package.json`.

## Run locally

Install and start the backend using the [root quickstart](../README.md#quickstart).
In a second terminal, starting from the repository root:

```bash
cd stickblade-web
npm ci
BACKEND_ORIGIN=http://127.0.0.1:8000 npm run dev
```

Open `http://localhost:3000`. Leave `NEXT_PUBLIC_API_BASE` unset: the browser
uses same-origin `/api/*`, proxied by Next.js to `BACKEND_ORIGIN`. Browser-facing
`localhost` URLs would point at the visitor's machine, not the hosted backend.

## Main routes

| Route | Purpose |
|---|---|
| `/` | Match setup, live progress, replay and blind voting |
| `/leaderboard` | Ratings with evaluation-cell filters and evidence context |
| `/history` | Recent matches |
| `/replay?id=…` | Shareable replay and voting |
| `/tournament` | Tournament brackets |
| `/account` | Optional Google sign-in, credit balance and Stripe Checkout |
| `/status`, `/dashboard` | Operational metrics |
| `/methodology`, `/research`, `/limitations`, `/trust`, `/reproducibility`, `/data` | Methods, evidence and data access |

Reveal is global per match: once its first vote is accepted, identities are
visible to everyone. Scripted/fallback evidence must not be mistaken for
real-provider model validation.

## Tests and production build

From this directory:

```bash
npm test                         # 5 interval + 6 component tests at merge 6ddf1ca
npm run check:player
npm run build
```

For the production browser suite, install the backend Python dependencies
in the root `.venv`, then:

```bash
npx playwright install --with-deps chromium
BACKEND_ORIGIN=http://127.0.0.1:8000 npm run build
PYTHON=../.venv/bin/python npm run test:e2e
```

Playwright starts disposable backend/frontend servers. Stop your development
servers first: ports 3000/8000 must be free. The configuration refuses builds
whose API rewrite targets a public backend. No provider keys are required.

## Optional paid accounts

Copy `.env.example` to `.env.local` and set `NEXT_PUBLIC_SUPABASE_URL` and
`NEXT_PUBLIC_SUPABASE_ANON_KEY`. Use only the public anon key in browser
configuration; the backend keeps its service-role key server-side. Enable
Google in Supabase Auth and add the deployment's `/account` callback URL to
the allowed redirect URLs. The backend separately needs `STRIPE_SECRET_KEY`,
`STRIPE_WEBHOOK_SECRET`, and `STRIPE_CREDIT_PACKS_JSON` for checkout. A new
paid bracket requires enough credits for its conservative maximum quote at
admission; individual fights still reserve and settle separately. Free and
scripted matches do not require this configuration.

## Deploy to Vercel

Import this repository and set the project root directory to `stickblade-web`.
Set **`BACKEND_ORIGIN=https://<your-backend-host>`** in the build environment,
leave `NEXT_PUBLIC_API_BASE` unset, then build/deploy. Rewrites are generated
at build time, so changing the backend target requires a rebuild.

See [deployment guidance](../docs/DEPLOYMENT.md) for storage migration and
post-deployment checks. A green preview does not prove the production
backend/database has been upgraded.

## Replay player

`public/player.js` is the frontend copy of `../stickblade/player.js`. Keep
both in sync after player changes; `components/ReplayPlayer.js` wraps the
plain JavaScript canvas renderer. Run `npm run check:player` after edits.
