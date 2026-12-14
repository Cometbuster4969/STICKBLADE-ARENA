# tools/

Research/dataset and operations CLIs. Run commands from the repository root
with the Python environment from the [root quickstart](../README.md#quickstart).
Tools that contact providers or a backend are **not offline**; inspect a plan
and budget before dispatching matches.

## Offline entry points

```bash
python tools/run_match.py spec
python tools/run_match.py simulate --a mock:duelist --b bot:pro --seed 42 --out /tmp/stickblade-match.json
python tools/verify_replay.py /tmp/stickblade-match.json
```

`verify_replay.py` reconstructs physics using stored decisions and timing and
accepts the simulate command's `{summary, replay}` envelope. In contrast,
`run_match.py verify <raw-replay.json>` checks structure and anti-gaming;
it does not re-simulate physics. Do not pass the envelope to that structural
checker. Legacy replays may lack the timing/current fingerprint needed for
reconstruction. Seeded model calls themselves are not reproducible.


## Scripts

### `verify_models.py`

Checks every id in `ARENA_MODELS` against its provider catalog (OpenRouter's
public models API, Groq's with `GROQ_API_KEY`) and flags retired `:free`
slugs before they cost users ~20s of retry-ladder time per match. `mock:`/`bot:`
ids are skipped. Run it after any free-tier rotation and before editing the
roster (the removal ledger lives in `stickblade/config.py`):

```bash
python tools/verify_models.py          # catalog check (free, no quota)
python tools/verify_models.py --live   # + 1-token completion per model (burns :free quota)
python tools/verify_models.py --json   # machine-readable
```

Exit 0 = all probed ids present, 1 = at least one DEAD id (fix the roster),
2 = provider unreachable (indeterminate — do not treat as a pass).

### `audit_frozen_pack.py`

Validates `research/frozen_pack_v1.yaml` structure. Verifies:
- 100 matches total
- 20 matches per weapon × 5 weapons
- No self-play
- Per-model slot coverage (the legacy audit checks a minimum of 4; this is not evidence sufficiency)
- All seeds unique
- All models exist on live backend

This legacy audit contacts the backend roster; it is not network-free.
Run at pack lock-time and after any manual edit:

```bash
python3 tools/audit_frozen_pack.py
```

Exit code 0 = pass. Prints per-model slot count.

### `run_calibration_batch.py`

The controlled **real-provider calibration batch** (next-step priority 1).
It is a calibration of the measurement pipeline, not a tournament: the
infrastructure has regression coverage, the model conclusions do not,
because nearly every stored match was fought by scripted baselines.

Design (`build_plan`): every unordered pair of the chosen models × every
cell of 2 weapons × 2 arenas × 2 control modes, N matches per pair, canvas
side alternated per cell so each model plays left and right equally, seed
= `base_seed + idx`, `strict` no-fallback policy, `standard` length. Every
result row carries the field list the plan asks for (`RESULT_FIELDS`:
benchmark/prompt/physics version, spec fingerprint, model requested + used
and provider per side, seed, weapon, arena, control mode, latency, tokens,
API calls, fallback status, eligibility status, evidence class).

The run ends with an **acceptance audit** (`audit.md` / `audit.json`):
100 % provider + model identified, 100 % eligibility recorded, no silent
fallback in strict mode, ≥ 95 % token coverage or the gap reported, failed
matches retained but excluded, and *real-provider evidence present*. A
scripted dry-run therefore always ends `NOT ACCEPTED` on exactly the last
check — that is the point.

```bash
# offline pipeline dry-run, no keys (≈10 s, 96 sprint matches)
SDL_VIDEODRIVER=dummy python3 tools/run_calibration_batch.py run --local \
    --models bot:pro,mock:duelist,bot:greedy,bot:distance --n 16 --length sprint \
    --out-dir research/calibration/dry-run

# plan the real batch (inspect design + match count before spending anything)
python3 tools/run_calibration_batch.py plan \
    --models groq:llama-3.3-70b-versatile,groq:openai/gpt-oss-120b,openai/gpt-oss-20b:free,google/gemma-4-31b-it:free \
    --n 24 --out research/calibration/2026-09/plan.json

# run it against a backend that has the provider keys (resumable, throttled)
python3 tools/run_calibration_batch.py run --backend https://<backend> \
    --plan research/calibration/2026-09/plan.json \
    --out-dir research/calibration/2026-09 --throttle-sec 90

# re-audit any results file later
python3 tools/run_calibration_batch.py audit research/calibration/2026-09/results.jsonl \
    --plan research/calibration/2026-09/plan.json
```

`--backend` posts `blind: true, flip: false` so the server pins canvas
sides to request order (the plan already balances them) and reads the
finished row back from `/api/export`, so the batch lands in the same
database the leaderboard reads. `--local` runs through `simcore` in
process and needs the provider keys in the environment for real models.
Earlier testing compared the paths using scripted matches. That does not
guarantee repeatable provider outputs or identical wall-clock latency.
Retain each run's plan, versions, results and audit rather than treating
an old scripted comparison as current real-provider evidence.

**Status (2026-09-09):** the runner is verified offline and end-to-end
against a local backend with scripted fighters. **No real-provider batch
has been run** — the sandbox has no `OPENROUTER_API_KEY` / `GROQ_API_KEY`.
Inspect `/api/data_quality` for the actual dataset evidence level; the
historical dry run does not establish the current deployed database state.

Throttle: the default 5 s between matches is for a local backend. Against
prod use `--throttle-sec 90` (40/hour) or check `security.py:RL_MATCHES_PER_HOUR`.

### `export_dataset.py`

Versioned public dataset release (priority 3) in the Hugging Face layout
`matches/ votes/ events/ actions/`, each as JSONL + CSV (+ Parquet when
pandas/pyarrow are installed), with `SCHEMA.json` (data dictionary),
`MANIFEST.json` (versions, counts, data-quality summary, SHA-256 of every
file, a Bradley–Terry snapshot), `SHA256SUMS` and a dataset-card README.
Every table goes through a column **whitelist** — `TABLES` in the script —
so API keys, provider headers, prompts, commentary, error text and anything
else not in the dictionary cannot leave the database.

```bash
# offline, from a local database (reads all replays for events/actions)
SDL_VIDEODRIVER=dummy python3 tools/export_dataset.py build \
    --db stickblade/arena_data/arena.db --out-dir research/exports --version v2026.09.09

# from a backend (fetches up to --replays per-match replays)
python3 tools/export_dataset.py build --backend https://<host> \
    --out-dir research/exports --version v2026.09.09 --replays 500

# anyone, later: hashes + refit the ranking from the files alone
python3 tools/export_dataset.py verify research/exports/v2026.09.09
sha256sum -c research/exports/v2026.09.09/SHA256SUMS
```

`verify` exits non-zero when any hash mismatches or when the Bradley–Terry
point estimates refitted from `matches` + `votes` differ from the
`ratings_snapshot` in the manifest — that is the "results regenerable from
exported data" criterion, checked mechanically. `tools/benchmark_report.py
--export <release>/matches/matches.jsonl` renders a report from a release
and its §0 names the dataset version and evidence level.

Releases are not committed to git (they can be large); publish them to the
HF dataset repo `Pioneer37/stickblade-matches` (needs `HF_DATASET_TOKEN`,
not yet done) or attach them to a GitHub release.

### `run_frozen_pack.py` — historical prompt-v1 pack

**Not a current-spec evaluation recipe.** The checked-in
`research/frozen_pack_v1.yaml` requires prompt version **1**; current code
uses prompt **2** and spec **1.2**. The runner preflight intentionally aborts
on a prompt mismatch. Do not change the version check or relabel historical
results just to make it run against the current backend.

The legacy audit and dry-run commands contact the configured backend:

```bash
python tools/audit_frozen_pack.py
python tools/run_frozen_pack.py --backend http://localhost:8000 --dry-run
```

The second command should refuse a current prompt-v2 backend. A new
current-spec pack needs a separately versioned design, pinned full spec
fingerprint, fresh results and an acceptance audit. Prefer the calibration
planner above for designing a controlled new batch. Backend/provider limits
and prices must be checked before a real run; old cost/ETA estimates are
not guarantees.

### Historical correlation analysis

Install `research/requirements.lock` in a separate Python environment. The
default command reproduces the original checked-in snapshots only:

```bash
python research/cross_benchmark_correlation.py
# Explicitly request the additional input; fails if the CSV is unavailable:
python research/cross_benchmark_correlation.py --include-frozen
```

The script does **not** auto-include a frozen-pack CSV by default. That CSV
is currently missing from the repository, so post-pack claims cannot be
reproduced. See [validation status](../research/VALIDATION_STATUS.md).
A completed batch or computable correlation does not automatically justify
removing uncertainty caveats, declaring model validity or raising a grade.
Publish the exact inputs, sample sizes, exclusions and uncertainty first.
