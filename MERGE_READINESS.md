# Main integration — local verification

> **Post-merge update:** PR [#14](https://github.com/Cometbuster4969/STICKBLADE-ARENA/pull/14)
> merged as `6ddf1caa610a1fd7b6778fe81cc1101d11aa3d65`. Its
> [main-branch CI run](https://github.com/Cometbuster4969/STICKBLADE-ARENA/actions/runs/48780713261)
> passed all 14 expanded jobs, including the container/API/reference gate,
> PostgreSQL suites, production browser tests and Python/Node matrices.
> The local verification below is a historical record from before that push;
> its push/remote-CI prerequisites have since been completed. Hosted schema
> migration, production rollout and research validation are not established
> by those checks.

## Scope and source revisions

- Working branch: `arena/e0f85532-stickblade-arena`.
- Remediation checkpoint: `b208dfa`.
- Integrated main: `b19db568f19bf229b24b4244db2fdf1970045bea`.
- Re-fetched main after validation; its tip still matched the merge parent.
- Introductory site is out of scope. Nothing was pushed, deployed or merged into main during this integration.

## Resolution decisions

Preserved main's `runtime.py`, `workers.py` and `prompts.py` extraction rather
than restoring the old server monolith. Runtime owns one store, queues and
shared live/configuration state. HTTP imports retain their compatibility
re-exports. The extracted worker retains strict fallback defaults and blind
pre-fight identity protection from the remediation checkpoint.

Preserved upstream collection guards, vote/leaderboard regression, balance
fight-signature deduplication, and Vitest voting tests. `npm test` now runs
both Node interval tests and Vitest components; Playwright remains separate.
Regenerated the dependency lock and verified a clean `npm ci`.

The intentional current protocol is **benchmark 1.2 / physics 1.0 / prompt 2 /
Pymunk 7.3.1 / fingerprint `b0efa5eaafab`**. Updated the upstream pin regression
and CI assertions accordingly. Main's historical 7.3.0/spec 1.0 pin is not
the current engine contract. Older fingerprints remain distinct rating
pools; no historical rows were relabelled to the current spec. Historical
balance data and deduplication tooling remain, but current balance verdicts
remain withdrawn pending an independently specified current-spec rerun.

Added 23 integration regressions covering shared runtime identities, prompt
compatibility exports, and a real extracted-worker seeded sprint, including
flip persistence, strict policy, current fingerprint and configuration cleanup.

## Fresh results on the integrated working tree

| Gate | Result |
| --- | --- |
| Full Python suite, bare pytest collection, real PostgreSQL enabled | **371 passed**, no skips, 45.01 s |
| Frontend Node interval tests | **5 passed** |
| Frontend Vitest VotePanel components | **6 passed** |
| Next.js production build with local API proxy | Passed |
| Production Playwright Chromium | **6 passed**, 13.1 s |
| Replay-player smoke | Passed; 538 draw calls |
| Runtime fingerprint/installed engine | `b0efa5eaafab` / 7.3.1 |
| CI inline backend compile/import, all five weapons, three arenas, storage, audit-fix and brain-routing smoke scripts | Passed |
| CI roster-policy and JSX/JS balance scripts | Passed |
| npm audit | 0 reported vulnerabilities |
| pip-audit, hashed runtime lock | No known vulnerabilities |
| pip check | No broken requirements |
| Bandit configured medium severity/confidence gate, skips B101/B404/B608 | 0 findings |
| Historical analysis in separate hash-locked environment | Passed |
| Explicit request for unavailable frozen-pack input | Failed loudly as required |
| Git whitespace check | Passed |

Initial database and browser runs exposed sandbox setup errors (wrong local
PostgreSQL role; missing Chromium library search path). Neither was counted
as a passing run. Corrected local role/library configuration and reran both
successfully. Those sandbox-specific settings are not production configuration.

Key reproduction commands (disposable database only):

```bash
# Install the hash-locked runtime and pinned development requirements first.
STICKBLADE_TEST_POSTGRES=postgresql://arena@127.0.0.1:55432/stickblade_test \
  SDL_AUDIODRIVER=dummy .venv/bin/python -m pytest -q --tb=short

cd stickblade-web
npm ci
npm test
BACKEND_ORIGIN=http://127.0.0.1:8000 npm run build
# Install Chromium/system dependencies using Playwright before the normal run.
PYTHON=/absolute/path/to/.venv/bin/python npm run test:e2e
npm run check:player
npm audit
```

The sandbox used an existing Chromium binary with
`CHROMIUM_EXECUTABLE=/tmp/chromium` and `LD_LIBRARY_PATH=/tmp/al2023/lib`.
Normal CI installs Chromium with `playwright install --with-deps chromium`.
PostgreSQL CI uses its own `postgres` role/service; the local `arena` role
is not a required schema user.

## Remaining release gates

**Locally integrated and validated; remote merge authorization is not implied.**

- Push this branch and require GitHub CI on the resulting merge revision,
  including the Python 3.11/3.12/3.13 and Node 22/24 matrix jobs. This sandbox
  exercised Python 3.11 and Node 22.22.3, not the entire remote matrix.
- Docker is unavailable in this sandbox. The required container/API/reference
  parity gate is configured but has not been executed locally.
- Before deployment: back up the hosted database and apply the complete SQL
  migration; confirm hosted Supabase RPC/storage behavior and verify live build
  SHA, fingerprint, metrics and bundled weapon reference after rollout.
- No source-code test establishes independent research validity or reproduces
  unavailable post-frozen-pack evidence. See `research/VALIDATION_STATUS.md`.
