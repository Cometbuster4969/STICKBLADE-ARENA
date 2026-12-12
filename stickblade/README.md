# STICKBLADE ARENA — Engine and server

Physics-based, turn-driven fights between LLMs or explicit scripted fighters.
The backend provides match simulation, replay recording, blind voting and
version-isolated ratings. Start with the [root README](../README.md) for
project scope, limitations and frontend setup.

## Install and run

Commands below start at the **repository root**. Use Python 3.11–3.13 and
install the SDL libraries listed in [local development](../docs/LOCAL_DEV.md).

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install --require-hashes -r stickblade/requirements.lock
SDL_VIDEODRIVER=dummy python -m uvicorn server:app --app-dir stickblade --port 8000
```

Check `/api/health`, `/api/version` and `/api/benchmark/spec` on port 8000.
For a desktop duel (requires a display), run in a separate terminal with
the Python environment activated:

```bash
cd stickblade
python main.py --p1 mock:berserker --p2 mock:duelist --weapon sword --sharp tip
```

For headless use without a server, from the repository root:

```bash
python tools/run_match.py simulate --a mock:duelist --b bot:pro --seed 42 --out /tmp/stickblade-match.json
python tools/verify_replay.py /tmp/stickblade-match.json
```

## Fighter types and fallback

| Kind | Configuration |
|---|---|
| `mock:duelist`, `mock:berserker` | Explicit scripted personalities; no network |
| `bot:random`, `bot:greedy`, `bot:distance`, `bot:pro` | Explicit heuristic baselines; no network |
| OpenRouter model ID | `OPENROUTER_API_KEY`, or supported request-scoped BYOK |
| `groq:<model-id>` | `GROQ_API_KEY` |
| `gpt`, `gemini` | Legacy direct adapters using `OPENAI_API_KEY` / `GEMINI_API_KEY` |

Provider availability and pricing can change; inspect `/api/models` rather
than assuming every historical model ID is still served. Missing keys or
provider failures can substitute scripted decisions. Substitution is
recorded as fallback, **never eligible for ranked Elo under any policy**.
The API and desktop CLI default to `strict`; the offline `run_match.py
simulate` helper defaults to `operational` viewing continuity. Explicit
scripted baselines are not real-provider evidence.

## Rules and benchmark identity

- Five weapons: sword, dagger, spear, flail and bow, with weapon-specific
  dangerous zones from `/api/weapons`.
- Macro actions or joint-level control; normal, ice and low-gravity arenas.
- Match lengths: sprint 4, standard 12, full 24 turns. A fight can end earlier.
- Current protocol: benchmark **1.2**, physics **1.0**, prompt **2**,
  Pymunk **7.3.1**, fingerprint **`b0efa5eaafab`**.
- Ratings isolate model × sharp zone × weapon × mode × arena × blindfolded
  variant × spec fingerprint. Historical pools are not current-spec ratings.

These are operational evaluation rules, not proof of general reasoning or
spatial intelligence. See the [spec](../docs/BENCHMARK_SPEC.md) and
[methodology](../METHODOLOGY.md) for damage, termination and evidence limits.

## API, storage and privacy

See [API documentation](../docs/API.md) for request/response details.
Before a blind match is revealed, public responses omit model identities
and provider-generated prose. The first accepted vote reveals that match
**globally**, not only to that voter. This is not cryptographic anonymity.

Local storage uses SQLite. Supabase requires `SUPABASE_URL`, `SUPABASE_KEY`
and the complete `supabase_schema.sql` migration, including the atomic
`record_match_vote()` RPC. Back up a hosted database before migration.
Do not expose keys in frontend environment variables or commit them.

## Module map

| Module | Responsibility |
|---|---|
| `server.py` | FastAPI routes, request validation, middleware, worker startup |
| `runtime.py` | Shared store, queues, counters, live/configuration state |
| `workers.py` | Match simulation and tournament queue workers |
| `brains.py` | Provider transport, routing, retries and fallback |
| `prompts.py` | Versioned prompts and state serialization |
| `main.py` | Match orchestration and desktop entry point |
| `benchmark.py` | Frozen specification, provenance and eligibility |
| `ragdoll.py`, `weapons.py`, `moves.py`, `joint_mode.py`, `combat.py` | Physics and control |
| `recorder.py`, `replay_verifier.py`, `player.js` | Record, reconstruct and display replays |
| `privacy.py`, `security.py` | Public blind boundary and request protections |
| `storage.py`, `storage_supabase.py`, `storage_contract.py` | Persistence and storage contract |

## Tests and deployment

Run `python -m pip install -r requirements-dev.txt`, then
`SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy python -m pytest -q` from the root.
PostgreSQL tests require a disposable database named `stickblade_test`; CI
provides it. Legacy `test_*.py` files inside this engine directory are
standalone harnesses; use the root `tests/` suite for pytest collection.

See [deployment](../docs/DEPLOYMENT.md), [environment variables](../docs/ENVIRONMENT.md)
and [research validation status](../research/VALIDATION_STATUS.md).
Physics/rule/prompt edits can change benchmark identity: update versions,
pins and regression expectations deliberately rather than reusing old ratings.
