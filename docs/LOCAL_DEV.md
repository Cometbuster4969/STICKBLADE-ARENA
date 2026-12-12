# Local development guide

The engine can run **offline, with no API key**, using explicit `mock:*` or
`bot:*` fighters. Those are declared baselines, not provider fallbacks.
Selecting an LLM without a key substitutes a scripted brain, records fallback
and excludes ranked Elo. Backend/provider batch tools may require network access.

## First run

```bash
# system libs for pygame/pymunk (Debian/Ubuntu)
sudo apt-get install -y libsdl2-2.0-0 libsdl2-image-2.0-0 libsdl2-mixer-2.0-0 \
                        libsdl2-ttf-2.0-0 libfreetype6

cd stickblade
python -m pip install --upgrade pip
pip install --require-hashes -r requirements.lock
pip install -r ../requirements-dev.txt     # dev-only test/security tools
SDL_VIDEODRIVER=dummy uvicorn server:app --reload --port 8000
```

In a second terminal, starting from the repository root:

```bash
cd stickblade-web
npm ci                                   # honor the committed lockfile
npm run dev                              # http://localhost:3000
npm test                                 # Node intervals + Vitest components
```

The frontend defaults to **same-origin** API calls: `next.config.mjs` proxies
`/api/*` to `BACKEND_ORIGIN` (`http://127.0.0.1:8000` by default). No CORS, no
hard-coded host, works from a phone on the same LAN.

## Tests

```bash
python3 -m pytest -q                           # isolated suite; PostgreSQL tests need a disposable DB
python3 -m pytest tests -q -k physics          # one subset
python3 -m pytest tests/test_replay_determinism.py -q -vv
```

`tests/conftest.py` sets `SDL_VIDEODRIVER=dummy` and raises the rate limits so
rapid-fire API tests don't trip `503 arena is busy`. It does not touch the
production defaults in `stickblade/security.py`.

**Always run pytest from the repo root, without a path, or with `tests`.**
`pytest.ini` pins `testpaths = tests` because five files in `stickblade/`
match `test_*.py` but are procedural scripts, not pytest modules
(`test_bow_mobility.py`, `test_headless.py`, `test_phases.py`, and the two
Supabase regression scripts). Importing one simulates a match, writes
`battle_log_*.json` into the CWD, and `test_bow_mobility.py` calls
`sys.exit(0)` — which aborts the session with `INTERNALERROR`. They still run
directly (`SDL_VIDEODRIVER=dummy python stickblade/test_bow_mobility.py`), and
`stickblade/conftest.py` keeps them out of collection even if you point pytest
at that directory.

Frontend component tests are Vitest + jsdom + Testing Library, scoped to the voting
surface (`stickblade-web/tests/VotePanel.test.js`). They exist to catch a
leak path the backend suite cannot see: a model name reaching the DOM through
text or an `aria-label` before the vote. Run them with `npm test` in
`stickblade-web`; CI runs them on Node 22 and 24. **Node 22.22.2+ (22.x) or Node 24.x is
required** — vitest 5 and jsdom 31 both dropped Node 20, so `npm test`
does not run there (the Next.js build itself still works on older
runtimes).

## Offline tools

`tools/run_match.py` is the single entry point:

```bash
./tools/run_match.py spec                 # print the frozen spec
./tools/run_match.py spec --json          # machine-readable
./tools/run_match.py simulate --a mock:duelist --b bot:pro --seed 42
./tools/run_match.py verify <raw-replay.json> # structural audit, not physics reconstruction
./tools/run_match.py demo                 # regenerate public/demo_replay.json
./tools/run_match.py batch --a bot:pro --b bot:greedy --n 20
./tools/run_match.py balance --n 8 --md-out research/balance_report.md
./tools/run_match.py export --db path/to/arena.db --out-dir research/exports/ --all-formats
./tools/run_match.py report --export research/exports/x.json --period 2026-09
./tools/run_match.py loadtest --backend http://localhost:8000 --waves 1,5
```

If a tool complains `ModuleNotFoundError: No module named 'server'`, run it
with `PYTHONPATH=stickblade` from the repo root.

## Troubleshooting

**`pygame.error: No available video device`**
Set `SDL_VIDEODRIVER=dummy`. Every headless path (tests, CI, tools) needs it.

**`503 arena is busy`**
The queue cap (`MAX_QUEUE`, default 10) is full — usually a batch run. Raise it
(`MAX_QUEUE=200`) or wait. This is the spend guard, not a bug.

**`429 Too Many Requests`**
Per-IP limits: 50 matches/hour, 100 votes/hour, 120 requests/minute. For local
work set `RL_MATCHES_PER_HOUR=10000 RL_VOTES_PER_HOUR=100000
RL_REQS_PER_MIN=100000 MAX_MATCHES_PER_DAY=100000`, or set `ADMIN_TOKEN` and
send `X-Admin-Token`.

**Seeded matches don't replay identically**
They should — this is enforced by `tests/test_replay_determinism.py`. If they
don't, a brain is drawing from Python's **global** `random` instead of its own
`self.rng`, or a scripted-vs-scripted match is being threaded. See
`stickblade/brains.py:708` and `stickblade/main.py:229`.

**`invalid sharp zones ['tip'] for weapon 'bow'`**
Sharp zones are per weapon. Valid sets: sword/dagger `tip, edge, back_edge,
pommel`; spear `tip, shaft, butt`; flail `ball, spikes, chain, handle`; bow
`arrowhead, arrow_shaft, bow_limb`.

**The demo fight flags an anti-gaming warning**
Regenerate it and check: `./tools/run_match.py demo && ./tools/run_match.py
verify stickblade-web/public/demo_replay.json`. Scripted fighters repeat
actions, so a demo that kills early often trips "repeated identical action" —
the committed demo (seed 101) was chosen because it is clean.

**`next build` fails fetching fonts**
It shouldn't — fonts are self-hosted from `@fontsource/*` via
`next/font/local`. If you see a Google Fonts error, a dependency didn't install;
run `npm install` again and check `@fontsource/inter` is in `package.json`.

**Stale `battle_log_*.json` files in the working tree**
Tools write logs to `os.devnull` by default now. Any you find came from a
direct `Match()` call without `log_path`.

**Database is empty after a restart**
Local SQLite lives in `STICKBLADE_DATA_DIR` (default `arena_data/`, relative to
where you started the process). Start from the same directory, or set the
variable to an absolute path.

## Repository conventions worth knowing

- Every claim you make in a PR needs a `file:line` citation
  ([AGENTS.md](../AGENTS.md) §0.5).
- Changing physics or prompting without a version bump invalidates every
  published result. The CI fingerprint assertion is the tripwire.
- Accessibility state lives on `<html data-motion|data-contrast|data-fx>` and is
  styled purely in CSS — don't add JS branches for it.

`npm test` runs both Node interval tests and Vitest components. Production
browser tests are separate: build with `BACKEND_ORIGIN=http://127.0.0.1:8000`
then run `npm run test:e2e` (install Chromium with Playwright first).
Use Node 22.22.2+ or Node 24; older Node 22 releases do not satisfy jsdom.
See `MERGE_READINESS.md` for integration evidence and deployment prerequisites.
