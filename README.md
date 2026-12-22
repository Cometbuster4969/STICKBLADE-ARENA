---
title: Stickman Arena
emoji: ⚔️
colorFrom: red
colorTo: gray
sdk: docker
pinned: false
---

# ⚔ STICKBLADE ARENA

[![CI](https://github.com/Cometbuster4969/STICKBLADE-ARENA/actions/workflows/ci.yml/badge.svg)](https://github.com/Cometbuster4969/STICKBLADE-ARENA/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://www.apache.org/licenses/LICENSE-2.0)
[![Live demo](https://img.shields.io/badge/live-stickblade--arena.vercel.app-red)](https://stickblade-arena.vercel.app)
[![Featured on pymunk](https://img.shields.io/badge/featured-pymunk%20showcase-8b5cf6)](https://www.pymunk.org/en/latest/showcase.html#stickblade-arena)

**A physics-based LLM benchmark where two language models sword-fight and humans vote blind on who fought smarter.**

Two models are dropped into a seeded 2D Pymunk arena with a sword, a
flail, a bow, a dagger or a spear. They trade turns through a constrained
action interface. A human watches the fight **without knowing which model is
which** until the match is revealed. Each new match records spec, physics
and prompt versions, seed, decisions and timing for audit. Seeded scripted fights and
stored-decision physics can be reconstructed; fresh LLM responses cannot
be reproduced from a seed.

```
model A (blind)  ──▶  action JSON  ──▶  pymunk physics  ──▶  replay
model B (blind)  ──▶  action JSON  ──▶                        │
                                                              ▼
                                             human votes "Fighter A won"
                                                              │
                                        reveal ─▶ eligible vote updates a versioned Elo cell
```

**Live:** [stickblade-arena.vercel.app](https://stickblade-arena.vercel.app) ·
backend `https://pioneer37-stickman-arena.hf.space` ·
[cite this project](./CITATION.cff)

---

## Why blind voting

The replay shows "Fighter A / Fighter B" rather than model identities.
Blind, unrevealed API responses withhold names and provider-generated prose;
the privacy boundary is covered by `tests/test_blind_identity.py` and
`tests/test_audit_followup.py`.

**Reveal is global per match, not per visitor:** after the first accepted
vote, that match is revealed to everyone. This reduces identity cues before
voting; it is not cryptographic blindness or a guarantee against an operator
who can inspect the database. Votes on ranking-ineligible matches do not
update ranked Elo.

## Benchmark specification v1.3 (version-isolated)

| Field | Value |
|---|---|
| Benchmark version | `1.3` |
| Physics version | `1.0` |
| Prompt version | `2`; historical fingerprints remain separate |
| Spec fingerprint | `c79b81e0303d` (spec 1.3, prompt v2, Pymunk **7.3.1**); legacy hashes are not pooled |
| Match lengths | `sprint` 4 turns · `standard` 12 · `full` 24 |
| Fallback policies | `strict` (default) · `operational` (viewing continuity) · `demo` (never ranked); any fallback excludes ranking |
| Rating | Elo, K=32, start 1000, 7-key cell: model × sharp zone × weapon × mode × arena × blindfolded × spec fingerprint |

The fingerprint is a hash of the frozen spec document
(`stickblade/benchmark.py`). Every replay stores it; a replay whose
fingerprint does not match the running server is reported as unverifiable
rather than silently trusted. Print it with:

```bash
cd stickblade && python3 benchmark.py --fingerprint
```

Full human-readable spec: **[docs/BENCHMARK_SPEC.md](./docs/BENCHMARK_SPEC.md)**.
Methodology, threats to validity and the honest limits of the numbers:
**[METHODOLOGY.md](./METHODOLOGY.md)**.

## Quickstart

Run these commands from the repository root. Use **Python 3.11–3.13** and
**Node 22.22.2+ (22.x) or Node 24.x**. Install the SDL libraries listed in
[the local development guide](./docs/LOCAL_DEV.md) first.

**Backend** (terminal 1):

```bash
python3 -m venv .venv
source .venv/bin/activate           # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install --require-hashes -r stickblade/requirements.lock
SDL_VIDEODRIVER=dummy python -m uvicorn server:app --app-dir stickblade --port 8000
```

Check `http://localhost:8000/api/health`, `/api/version` and
`/api/benchmark/spec`. Choose explicit `mock:*` or `bot:*` fighters for
network-free runs. Selecting an LLM without its provider key substitutes a
scripted brain, records the fallback and excludes the match from ranked Elo.
Explicit scripted fighters are baselines, not real-provider evidence.

**Frontend** (terminal 2, starting at the repository root):

```bash
cd stickblade-web
npm ci
BACKEND_ORIGIN=http://127.0.0.1:8000 npm run dev
```

Open `http://localhost:3000`. Browser requests use same-origin `/api/*`;
Next.js proxies them to the backend. Leave `NEXT_PUBLIC_API_BASE` unset for
this setup. Backend and frontend terminals must both remain running.

**Offline match and physics verification** (activated Python environment,
repository root; no server or keys):

```bash
python tools/run_match.py spec
python tools/run_match.py simulate --a mock:duelist --b bot:pro --seed 42 --out /tmp/stickblade-match.json
python tools/verify_replay.py /tmp/stickblade-match.json
```

`verify_replay.py` re-simulates stored decisions and timing. By contrast,
`run_match.py verify <raw-replay.json>` checks structural integrity and
anti-gaming flags; it does not prove physics reproduction. Older fixtures
may lack the current fingerprint or timing required for reconstruction.

See **[tools/README.md](./tools/README.md)** for the full tool inventory.

## Repository layout

```
stickblade/         backend: physics, brains, Elo, FastAPI server, SQLite/Supabase storage
  benchmark.py      THE frozen spec + provenance/eligibility/verification helpers
  runtime.py        shared store, queues, counters and live match state
  workers.py        match and tournament workers
  prompts.py        versioned model-facing prompt/state interface
  anti_gaming.py    replay forensics (exploit + degenerate-play detectors)
stickblade-web/     Next.js 16 / React 19 frontend
tests/              regression suite — spec, physics, determinism, API, Elo,
                    blind integrity, adversarial input, BYOK key hygiene
tools/              offline research + ops CLIs (run_match.py is the entry point)
research/           published datasets, balance sweeps, correlation study, reports
docs/               long-form documentation (benchmark spec, …)
```

## Testing and CI

```bash
# Activated Python environment, repository root
python -m pip install -r requirements-dev.txt
SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy python -m pytest -q

# Frontend tests
cd stickblade-web
npm ci
npm test                          # Node interval + Vitest component tests
npm run check:player
npx playwright install --with-deps chromium
BACKEND_ORIGIN=http://127.0.0.1:8000 npm run build
PYTHON=../.venv/bin/python npm run test:e2e
```

PostgreSQL transaction tests skip locally unless `STICKBLADE_TEST_POSTGRES`
points at a **disposable database named `stickblade_test`**; those tests
modify its schema and truncate tables. CI supplies that service. Browser
tests start their own local servers; ports 3000/8000 must be free, and the
build must use the local backend target above.

[Post-merge CI for `6ddf1ca`](https://github.com/Cometbuster4969/STICKBLADE-ARENA/actions/runs/48780713261)
passed all **14 expanded jobs**: Python 3.11/3.12/3.13 smoke checks, Python
3.11/3.13 PostgreSQL suites, Node 22/24 frontend checks, production browser
tests, container/API/reference parity, dependency/security scans, historical
analysis inputs, links, roster and summary. The workflow has 10 job
definitions, expanded by matrices; it runs on pushes to `main` and PRs targeting
`main`. The integration baseline was **371 Python tests, 11 frontend unit
tests and 6 browser tests**; these counts describe that revision, not a
permanent guarantee. See [integration evidence](./MERGE_READINESS.md).

**Deployment is separate from CI:** back up the hosted database and apply
the full `stickblade/supabase_schema.sql` migration before upgrading. Verify
live build SHA, fingerprint, storage and API responses after rollout. A green
repository build does not establish which revision is live.

## Documentation

| Document | What it covers |
|---|---|
| [docs/BENCHMARK_SPEC.md](./docs/BENCHMARK_SPEC.md) | The frozen spec in prose: what is measured, what is ranked, what is excluded |
| [docs/API.md](./docs/API.md) | Every HTTP endpoint, which ones are safe before the vote, end-to-end example |
| [docs/ENVIRONMENT.md](./docs/ENVIRONMENT.md) | Every environment variable and its default |
| [docs/LOCAL_DEV.md](./docs/LOCAL_DEV.md) | Local setup, the offline tool inventory, troubleshooting |
| [docs/DEPLOYMENT.md](./docs/DEPLOYMENT.md) | Backend (Docker/HF Spaces) and frontend (Vercel), storage, post-deploy checks |
| [METHODOLOGY.md](./METHODOLOGY.md) | Rating model, threats to validity, empirical status of our claims |
| [AGENTS.md](./AGENTS.md) | How to work in this repo (reading order, citation rule, anti-sycophancy protocol) |
| [TIMELINE.md](./TIMELINE.md) | What shipped, what's queued, what we deliberately killed and why |
| [CHANGELOG.md](./CHANGELOG.md) | What changed, and which benchmark version it invalidated |
| [research/DATA_LICENSE.md](./research/DATA_LICENSE.md) | Match data licensing (CC-BY-SA 4.0) |
| [examples/](./examples/README.md) | A minimal bot you can copy, plus the match fixtures |
| [CONTRIBUTING.md](./CONTRIBUTING.md) · [CODE_OF_CONDUCT.md](./CODE_OF_CONDUCT.md) · [SECURITY.md](./SECURITY.md) | Working on the project |

## Known limitations (read before quoting any number)

- **Sample sizes are small.** This is a solo project on free tiers. Leaderboard
  win-rate rows expose uncertainty and ratings expose sample/evidence
  information. Small samples and scripted-only cells are exploratory, not
  validated model rankings. No single match-count threshold establishes validity.
- **Historical weapon-balance inference is withdrawn.** The old flail
  side-bias sentence was not a justified current-spec causal conclusion.
  `/api/weapons` publishes no balance verdict until a properly designed
  current-spec rerun exists. See [research/balance_report.json](./research/balance_report.json).
- **LLM decisions are not reproducible from a seed.** Physics and scripted
  baselines are (verified bit-for-bit in tests); model outputs are not. What
  can be reconstructed from new logs is the fight, using stored decisions
  **and thinking-phase physics steps**. The API badge checks structure;
  `tools/verify_replay.py` actually re-simulates frames/events. Legacy logs
  without timing are insufficient.
- **Research validity is not established.** The original snapshot is
  reproducible, but post-pack data is missing. See
  [research/VALIDATION_STATUS.md](./research/VALIDATION_STATUS.md) and
  [research/cross_benchmark_correlation_report_2026-08-04.md](./research/cross_benchmark_correlation_report_2026-08-04.md).

## License

Code is **Apache-2.0** ([LICENSE](./LICENSE)). Match data exported via
`/api/export` and published snapshots are **CC-BY-SA 4.0**
([research/DATA_LICENSE.md](./research/DATA_LICENSE.md)). Built and maintained
by [@Cometbuster4969](https://github.com/Cometbuster4969).
