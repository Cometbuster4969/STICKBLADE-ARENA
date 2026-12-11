> **Follow-up:** [AUDIT_FOLLOWUP.md](AUDIT_FOLLOWUP.md) records the current local remediation, additional audit findings and remaining unverified gates. This review is the historical baseline, not the current score.

# STICKBLADE ARENA — repository review

> Baseline audit of `9ef8667`, before remediation. See [REMEDIATION_REPORT.md](./REMEDIATION_REPORT.md) for subsequent fixes and validation; the original findings/line references below are intentionally retained.

**Review date:** 2026-10-31  
**Tree reviewed:** `9ef866722e42566ad7c51761071f6b12ea6f3e38`  
**Branch:** `arena/e0f85532-stickblade-arena`  
**Overall rating: 6.7 / 10** against a public evaluation-product standard, not an age-adjusted or solo-developer standard.

## Verdict

This is a substantial, working evaluation application, not a mockup. Physics matches, replay playback, multiple control regimes, uncertainty-aware ratings, data-quality labels, offline tools, and a meaningful regression suite are present. The strongest part is the offline simulation and tooling. The weakest part is the contract between the public benchmark claims and the actual API/storage behavior.

I would approve continued development and use as an experimental arena. I would **not yet sign off on its blind-ranking guarantees, verified-replay claims, or production vote-accounting correctness**. Those are not speculative objections: several fail in local reproductions below.

### Scope and limits

All **188 tracked files** were opened and inventoried. Python was AST-parsed; JSON/JSONL/CSV data was parsed; image signatures and PNG dimensions were checked; the frontend was compiled and its player smoke-tested. High-risk code paths received focused manual reading and targeted reproductions. The appendix distinguishes that focused inspection from structural inspection.

This is **not** a claim that every line of all 188 files was manually audited. Large data artifacts and lockfiles were inspected structurally rather than read line by line. PNG/ICO assets were not visually graded. No live deployment, actual paid provider, or real Supabase/Postgres instance was tested. The Supabase concurrency reproduction uses a controlled fake REST layer modeling a duplicate insert, not a real database. No exploit traffic was sent to production. This report changes no application code.

## Ratings and rubric

10 means independently trustworthy and well-maintained in its advertised role; 8 means strong with limited gaps; 6 means useful but needs important corrections; 4 means central guarantees are unreliable.

| Dimension | Score | Weight | Evidence and reason |
|---|---:|---:|---|
| Architecture / maintainability | 7.5 | 15% | Distinct combat, recording, ratings, costs, data-quality and tool modules. But `server.py:314-539` combines orchestration and presentation, `brains.py:1027-1213` combines retry/failover/accounting, and the storage implementations have divergent contracts (`storage.py:698`, `storage_supabase.py:522`). |
| Physics / offline functionality | 8.0 | 15% | Simulation-time hit cooldowns and explicit damage model (`combat.py:53-69`, `combat.py:128-138`); reusable headless runner (`tools/simcore.py:52-97`); passing weapon/arena/determinism regressions (`tests/test_physics_regression.py:42-61`, `tests/test_replay_determinism.py:37-59`). Published flail bias remains a constraint (`research/balance_report.md:17-29`). |
| Frontend implementation / UX | 7.5 | 10% | Replay navigation and accessible controls (`components/ReplayPlayer.js:109-187`, relative to `stickblade-web/`), explicit vote axes (`components/VotePanel.js:79-145`), waiting/recovery UI (`components/WaitPanel.js:86-126`). Build and player smoke pass. Deduct for F10/F11 and asynchronous fetch races (`app/leaderboard/page.js:102-126`). No browser visual or assistive-technology certification implied. |
| Tests / verification | 7.5 | 15% | 252 passing pytest cases; multiple standalone harnesses; player smoke. Important omissions: nested identity checks (`tests/test_blind_identity.py:63-74`), production vote-write concurrency, provider accounting, and real database contracts. CI's separate fingerprint assertion fails on this fresh install (`.github/workflows/ci.yml:530-552`). |
| Security / abuse resistance | 5.5 | 15% | Real validation, rate limits and CSP exist (`security.py:29-33`, `server.py:681-738`, `next.config.mjs:33-108`). Deduct for known dependency advisories, unrestricted paid diagnostic calls, and incomplete spend/queue accounting (F4/F6). This is not a claim of demonstrated remote-code execution. |
| Benchmark integrity / provenance | 5.0 | 15% | Rich provenance and data-quality classification (`benchmark.py:343-393`, `data_quality.py:88-153`) are valuable. But blind identity leaks, non-idempotent production voting, cross-version rating mixing, and overly strong verification labels undermine central guarantees (F1–F3/F5). |
| Research readiness | 6.0 | 10% | Davidson ties, match-unit bootstrap, explicit small-N handling (`ratings.py:69-189`, `ratings.py:252-339`); honest rejected scripted calibration (`research/calibration/dry-run/audit.md:13-26`). No checked-in accepted real-provider calibration; the post-pack correlation report references a missing result CSV (F12). |
| Documentation / reproducibility of setup | 7.0 | 5% | Broad API, deployment, licensing, contribution and methodology docs. Deduct for stale/incorrect executable claims: dependency audit in README vs workflow, version-keyed ratings claim, throughput claim, absent research artifact (`README.md:142-145`, `docs/DEPLOYMENT.md:111-117`, `docs/CAPACITY.md:42-46`, F12). |

Weighted result: **6.725, rounded to 6.7**. These are reviewer judgments, not measured statistical scores. Fixing a blocker does not automatically add a fixed number of points; the corresponding guarantee needs a regression test and verification too.

## What I actually ran

Environment: Python 3.11.2, Node 22.22.3, npm 10.9.8. Fresh virtualenv install resolved pygame 2.6.1 and pymunk 7.3.1. No application dependencies were upgraded in tracked files.

| Check | Result |
|---|---|
| `python -m pytest tests -q --tb=short --cov=stickblade --cov-report=term` | **252 passed**, 87.74 seconds with coverage instrumentation. |
| Coverage for that command | **55%** across the configured `stickblade` tree, including unexecuted standalone test scripts. Excluding those scripts gives roughly 61% runtime-code statement coverage. `brains.py` 47%, `server.py` 74%, `storage.py` 79%, `storage_supabase.py` 0%, `joint_mode.py` 0%. This does not include the separately run harnesses below. |
| All six `stickblade/test_*.py` scripts, run individually | All exited 0. Supabase read-side fake-REST tests pass. `test_phases.py` prints `model output schema ok: False` yet exits 0 (`test_phases.py:118-123`): not every printed check is an enforced assertion. |
| `npm ci --no-fund --no-audit` | Pass. |
| `npm run build` | Pass; 18 static pages generated; homepage first-load JS reported as 137 kB. |
| `npm run check:player` | Pass; 538 draw calls in its stubbed-DOM smoke. Not a real-browser E2E test. |
| Bandit with repository CI exclusions B101/B404/B608 | No medium/high findings; 38 low-severity issues in underlying counts. Not proof of application security. |
| `npm audit --json` | **5 affected packages: 1 critical, 4 high**. Packages: Next.js, nanoid, postcss, sharp, source-map-js. Counts describe affected packages, not five distinct exploitable app bugs. |
| `pip-audit` against this entire virtualenv | Reported findings only in the environment's pip 23.0.1 / setuptools 66.1.1, not the resolved application requirements. These bootstrap-tool findings are not attributed to project source. No Python lockfile/deployed environment was supplied. |
| Exact CI fingerprint assertion, separately reproduced | **FAIL**: expected `09de66effd02`, actual `0330fdac94ab` under pymunk 7.3.1 / prompt 2. |
| Repository-wide structural pass | All 188 files opened. No Python AST, JSON/JSONL parse, CSV-reader, or image-signature failures detected. CSV parsing is not scientific validation of its contents. |

The pytest suite being green is real. The full CI contract being green on a fresh install is **not** established: its fingerprint gate fails locally.

## Findings, ordered by importance

### F1 — High: blind voting leaks identities before the vote

**Evidence:** `stickblade/server.py:1295-1308` includes `model_used_a`, `model_used_b` and providers before the blind/voted condition. `stickblade/recorder.py:221-229` embeds unsanitized provenance and telemetry, and `stickblade/server.py:1351-1358` serves the replay without redaction. Public export returns match identities and flip (`stickblade/storage.py:552-565`, `stickblade/server.py:1971-1987`).

**Local reproduction:** created a blind seeded sprint between `mock:duelist` and `bot:pro`, waited until done, did not vote. With `voted: false`, status returned `integrity.model_used_a: "bot:pro"` and `model_used_b: "mock:duelist"`. Replay provenance returned both requested/used identities; export returned both picked models and `flip: 1`.

The tests only check selected top-level keys and fighter-name dictionaries (`tests/test_blind_identity.py:63-74`, `tests/test_blind_identity.py:104-113`). They do not recursively enforce the contract.

**Needed:** a public blind-payload allowlist covering every endpoint, nested object, replay field and export. Release full identity provenance only after the intended reveal boundary. Keep public research exports from becoming a second pre-vote reveal endpoint. Decide and document whether blindness is per match or per voter; currently voting/reveal is global to the match.

### F2 — High: Supabase duplicate votes can update Elo twice

**Evidence:** `stickblade/storage_supabase.py:522-528` reads the voted flag before any atomic claim. At `:553-564`, failed vote insertion is retried and then ignored. The code proceeds to the Elo RPC at `:576-580`, and only later patches `voted` at `:593-594`. The SQL RPC (`stickblade/supabase_schema.sql:262-376`) updates rating rows, but does not take the match ID, claim the vote or set the match's voted flag.

**Local controlled reproduction:** two threads both saw `voted=False`; the fake REST layer accepted one vote insertion and rejected subsequent insertions with a simulated unique conflict. **Both calls still invoked the Elo RPC and returned +16/-16.** This demonstrates the Python control-flow problem even with a unique vote index. A real Postgres integration test is still needed.

**Needed:** one idempotent database transaction covering vote claim, vote payload, eligibility, rating changes and match flag. Treat duplicate insertion as already voted, not permission to continue. Test concurrent same-match votes and interrupted transactions on both backends. SQLite also inserts its vote separately from its rating transaction (`storage.py:738-745`, `:765-804`), so crash consistency deserves testing there too.

### F3 — High: replay verification does not establish reproducibility

**Evidence:** `stickblade/benchmark.py:422-428` checks that version values are truthy and accepts an action-log length of `turns - 1`. It does not compare the fingerprint or version to a compatible specification. At `:462-465` it declares physics verified / result reproducible without resimulation. The UI promotes that to `verified` and `reproducible` (`stickblade-web/components/IntegrityBadge.js:44`, `:67-68`).

**Local reproduction:** a legitimate replay passed. Replacing its fingerprint with `WRONG` and its physics version with `999` **also passed**.

Additionally, physics steps during model thinking (`stickblade/main.py:485-492`); decision-wait step counts are not represented in the action entries (`main.py:315-325`). Reconstructing a real-provider trajectory from decisions and seed alone needs that timing behavior resolved or recorded. The existing deterministic tests exercise scripted brains, not arbitrary delayed provider decisions.

**Needed:** distinguish structural validity, compatible provenance and actual deterministic replay verification. Compare supported fingerprints, require complete ordered decisions, then replay and compare frames/outcomes before claiming reproducibility. Alternatively label the current check honestly as structural validation.

### F4 — High: the diagnostic endpoint bypasses paid-model and daily match controls

**Evidence:** `stickblade/server.py:885-925` exposes `/api/debug/openrouter_ping` publicly, accepts a syntactically valid arbitrary model and calls the server-funded provider directly. It does not use `security.check_model_spend_policy` or `check_match_allowed`; normal match creation does (`server.py:1167-1173`). The global request throttle still applies: this is **not** an entirely unthrottled endpoint.

`security.client_ip()` also unconditionally accepts `x-real-ip`, `cf-connecting-ip` and `fly-client-ip` (`security.py:96-100`). Only X-Forwarded-For is opt-in. Behind an edge that overwrites all trusted headers this may be safe; direct access or an edge preserving another accepted header is not. Deployment-header behavior was not tested here.

**Needed:** admin-gate or disable billable diagnostics in public deployments; apply spend restrictions to every provider call. Trust client-IP headers only from explicitly trusted proxy peers/guaranteed edge behavior. Verify that topology, rather than assuming every named header is authenticated.

### F5 — High: ratings are not actually segmented by version

**Evidence:** the Elo primary key is only `(model, sharp, weapon, mode, arena, blindfolded)` (`stickblade/supabase_schema.sql:102-115`; SQLite schema mirrors it). `stickblade/server.py:1565-1576` annotates rows with **current** prompt/physics/benchmark versions instead of the versions that earned them. `storage.py:1036-1077` retrieves preference pairs without a version filter, so the Bradley–Terry path also has no version boundary.

Both exporters also overwrite each stored row’s `prompt_version` with today’s value (`stickblade/storage.py:578-583`, `stickblade/storage_supabase.py:325-331`). That loses historical provenance in the public export even though the underlying match table has a version column.

This conflicts with the prompt-v2 soft-cutover description (`stickblade/brains.py:37-43`) and deployment documentation's version-keyed ratings claim (`docs/DEPLOYMENT.md:111-117`). A historical hard reset might avoid mixed data in a particular deployment, but it was not evidenced and would not implement the advertised soft cutover.

**Needed:** version-keyed rating cells and comparison queries, or an explicit verified reset/cutover with truthful metadata. Unknown legacy versions must remain unknown, not be inferred as today's version.

### F6 — High priority maintenance: vulnerable frontend dependency tree

**Evidence:** `stickblade-web/package.json:15-19` pins Next.js to **15.3.8**; the committed lockfile resolves the affected transitive packages. `npm audit` reports one critical and four high affected packages. Exact exposure varies by advisory, hosting and enabled features; no exploitability claim is made here.

The actual security workflow performs Bandit and secret scans (`.github/workflows/ci.yml:333-409`), but does **not** run npm audit or pip-audit, despite the README saying “dependency audit” (`README.md:142-145`).

**Needed:** update to supported patched versions, regenerate the lockfile and rebuild/retest; add dependency-advisory monitoring/gating with explicit exception review. Do not infer safety from a source-only static scanner.

### F7 — Medium/high: fresh installs break the supposedly frozen spec

**Evidence:** `stickblade/requirements.txt:1-8` contains lower bounds only, including `pymunk>=7.0`. The actual engine version enters the spec (`benchmark.py:109-115`) and thus its fingerprint (`benchmark.py:328-336`). CI asserts a fixed fingerprint (`.github/workflows/ci.yml:549-552`).

**Reproduction:** fresh install selects pymunk **7.3.1**, yielding **0330fdac94ab**, while CI expects **09de66effd02**. The exact assertion exits 1. This is dependency drift, not evidence that all Python tests fail: the 252-test suite passes.

**Needed:** lock the research/runtime dependency environment and record platform constraints. Keep upgrade-driven fingerprints intentional. Merely replacing the expected hash would move the problem to the next engine release.

### F8 — Medium: production storage drops vote metadata and lacks parity

**Evidence:** API calls `record_vote(..., axes=..., confidence=..., voter_tier=...)` (`server.py:1373-1376`); Supabase's signature lacks `voter_tier` (`storage_supabase.py:522`). The broad TypeError fallback calls it again with **only** `mid, choice` (`server.py:1377-1381`), dropping the optional axes and confidence too. `supabase_schema.sql:83-93`, `:174-177` lacks the tier migration.

Supabase also lacks `metrics_snapshot()`, while `/api/metrics` calls it and converts failure to an empty storage snapshot (`server.py:971-983`). Token/call columns present in SQLite's telemetry path are absent from the Supabase schema and persistence body (`storage_supabase.py:144-182`, `supabase_schema.sql:53-80`). `quality_rows()` explicitly falls back when these columns are unavailable (`storage_supabase.py:932-960`).

**Needed:** shared storage interface/contract tests for every backend; migrate and persist promised fields. Do not use broad TypeError handling as feature detection. Read-side parity harnesses are useful but do not cover these write contracts.

### F9 — Medium: token accounting cumulatively double-counts

**Evidence:** `brains.py:975-993` accumulates lifetime usage per brain and returns the full total. `brains.py:1144-1145` attaches that snapshot to a decision; `main.py:284-288` adds it again for every turn.

**Local reproduction:** two records of 100 prompt / 10 completion tokens produced a true lifetime total of **200 / 20 / 2 calls**, but match telemetry reported **300 / 30 / 3 calls**. Retry/buddy aggregation needs its own checks too: attaching only the successful brain's snapshot does not prove all attempts were included.

**Needed:** per-decision deltas, correct aggregation across every billed attempt, and adapter-level fake-provider tests spanning multiple turns. The pure `costs.py` tests cannot detect incorrect upstream usage collection.

### F10 — Medium: the rating UI groups clearly separated models as tied

**Evidence:** `stickblade-web/components/RatingTable.js:30-47` joins a descending-rating row when `r.ci_low <= cur.max_hi`. A lower-rated, completely disjoint interval normally satisfies that inequality too.

**Local Node reproduction:** A: rating 1200, CI [1150,1250]; B: rating 800, CI [750,850]. `tieBands()` returns **one band containing both**.

**Needed:** test interval overlap in both directions using an appropriate band representation. Add tests for disjoint, touching, overlapping, chained and disconnected-component intervals. Explain that interval overlap is a display heuristic, not by itself a pairwise significance test.

### F11 — Medium: copied iframe embeds conflict with the site's security policy

**Evidence:** `stickblade-web/components/ShareBar.js:54-57` emits an external iframe embed. `stickblade-web/next.config.mjs:53` sets `frame-ancestors 'none'`; `:68` also sets `X-Frame-Options: DENY` globally. There is no replay/embed exception in the header configuration.

**Needed:** either remove the embed affordance or design a constrained embeddable surface with deliberately scoped framing policy. Do not weaken the entire application's clickjacking protection just to make the button work.

### F12 — Medium: published research is not completely reproducible from this checkout

**Evidence:** `research/cross_benchmark_correlation_report_2026-08-04.md:5-10` calls its data checked in, including `research/frozen_pack_v1_results.csv`. That file is not in the 188-file inventory and does not exist here. `research/cross_benchmark_correlation.py:78`, `:104-105` only adds it if present, so reproducing the original snapshot is not equivalent to reproducing the report's post-pack result.

The calibration folder is commendably explicit that its 96-row run is scripted and **NOT ACCEPTED**, and that no real-provider calibration has been run there (`research/calibration/README.md:12-19`, `dry-run/audit.md:13-26`). Older organic snapshots exist; this is not a claim that the repository has no real-provider history.

**Needed:** publish the exact inputs and environment for the claimed post-pack analysis, separate original/post-pack commands, and retain the honest distinction between pipeline validation and model evidence.

### F13 — Medium: tournament work is undercounted by admission/spend limits

**Evidence:** tournament creation checks `check_match_allowed(request, jobs.qsize())` once (`server.py:1624`) then puts the bracket in a separate unbounded `tournament_jobs` queue (`server.py:565`, `:1645`). The bracket creates/runs each match inline without another admission charge (`server.py:584-612`). An eight-model bracket is seven simulations, not one. The normal queue size check does not include pending brackets.

**Needed:** reserve/count all bracket matches against the same spend budget and bound/check the tournament queue. Keep the simple single-instance design if it meets demand; correctness here does not require Celery/Redis.

## Smaller but concrete issues

- **Live hit attribution is wrong:** the event producer writes attacker **names** (`combat.py:115-118`), while the live ticker checks `attacker == 1` (`server.py:284-286`). Injecting a `Fighter A` hit through the publisher locally yielded `by: 'b'`. Use a single event schema and test both sides.
- **Leaderboard fetch races:** `stickblade-web/app/leaderboard/page.js:102-126` has no abort/generation guard; rapid filter changes can let an older response replace the newly selected cell. This is a code-path risk, not a browser-reproduced finding.
- **Capacity documentation overstates production throughput:** `docs/CAPACITY.md:42-46` claims provider waiting makes matches/min *higher*. `server.py:542-547` processes a regular match synchronously in a single queue worker. Slower provider calls occupy that worker longer; the published scripted ceiling does not establish higher real-provider throughput.
- **Container legacy replay page lacks its JS asset:** root `Dockerfile:20` copies only `stickblade/`; `/static/player.js` looks in the frontend sibling or a backend fallback that is not tracked (`server.py:2060-2082`). The deployed Next frontend is separate and unaffected. This concern follows from the image contents; Docker was not run.
- **Repeated historical instructions obscure reality:** `TIMELINE.md:89-130` still has old pending/do-not-push material; `AGENTS.md:116-127` still cites no pytest suite/no type hints as anchor-era deficits. Those descriptions are historical, not a reliable current scorecard.

## What is genuinely strong

1. **The simulation is substantive.** Per-contact weapon zones, controlled damage, a separate ragdoll model and alternative weapons/control modes are implemented (`combat.py:8-49`, `ragdoll.py:81-172`, `joint_mode.py:44-121`, `weapons.py:154-279`). The weapon/arena regression checks actually run matches.
2. **Research tooling is more than documentation.** Seeded batches, release manifests/hashes and integrity of dataset files have executable paths and tests (`tools/run_calibration_batch.py:124-179`, `tools/export_dataset.py:409-467`, `:547-585`, `tests/test_export_dataset.py:145-197`). File-hash verification is different from the overclaimed replay-physics verification in F3.
3. **The uncertainty work is real.** Tie-aware fitting, connected components and bootstrap match units are implemented, not just labels (`ratings.py:69-189`, `:192-249`, `:252-339`). F10 is a presentation bug, not a claim that this entire estimator is fake.
4. **Fallback visibility and evidence distinctions are thoughtful.** Mock substitution is explicitly tagged (`brains.py:1851-1864`), per-turn flags are recorded (`main.py:255-288`), and provider evidence is classified separately from requested model names (`data_quality.py:88-153`). These are good foundations even though the exposure/accounting paths need fixes.
5. **The frontend has usable workflow detail.** Waiting, retry/cancel, transcript, replay navigation, sharing and data-quality UI exist (`WaitPanel.js`, `TurnTranscript.js`, `ReplayPlayer.js`, `DataQuality.js`, all under `stickblade-web/components/`). React build and player smoke provide real but bounded evidence of functionality.

## How this differs from repository self-ratings

Historical scores are evidence of earlier opinions, not constraints on this review.

| Previous premise | Current evidence | Assessment |
|---|---|---|
| No pytest suite / no type hints (`AGENTS.md:116-120`) | `tests/` exists; 252 tests pass; signatures such as `benchmark.py:343-351` and `server.py:1219` have annotations. | Those old deductions are obsolete. |
| Atomic Elo RPC makes voting safe | RPC exists, but vote insertion and match claim are outside it; F2 reproduces two rating calls. | Row-update atomicity is not vote-transaction idempotency. |
| Blind evaluation enforced by tests (`README.md:53-61`) | Tests pass while nested identity payloads leak; F1. | Feature present, guarantee incomplete. |
| Version-pinned / verified replay means reproducible | Wrong version/fingerprint passes; F3. | Recorded provenance is not verified execution. |
| Current self-assessed research score 8.6 (`TIMELINE.md:17`) | Scripted-only rejected calibration, missing post-pack input, version mixing and blind leaks. | Tooling quality exceeds current evidence/guarantees. |

## What would move the grade

Prioritize existing correctness over new modes or infrastructure:

1. **Integrity gate:** close F1 and F2 with recursive all-endpoint blind tests and actual database concurrency/idempotency tests. This is the largest potential improvement to benchmark trust.
2. **Truthful provenance:** fix F3/F5/F7. Lock the simulation environment, implement version separation, and make verification labels correspond to checks actually performed.
3. **Security maintenance:** patch audited dependencies, gate diagnostics and account for tournament work (F4/F6/F13). Re-run audits and end-to-end smoke after changes.
4. **Production parity:** enforce storage contracts and correct token deltas (F8/F9); test fake provider failures, retries and multiple successful turns, then a small controlled real-provider run.
5. **Evidence and presentation:** fix tie bands, embeds and ticker attribution; publish the missing post-pack inputs; run and archive an accepted balanced real-provider calibration after the integrity fixes.

A green build is necessary, but it does not substitute for these contracts. With the first four groups fixed and tested, an **8+ engineering score** would be defensible. Research validation still needs its own evidence; more features alone do not establish it.

## Appendix — every tracked file

Inventory below covers the 188 files in the reviewed tree, not this newly generated report. “Focused” means targeted manual inspection, not an exhaustive line-level security audit. “Structural” means opened and checked for role/structure, parsing where applicable, build/test inclusion and cross-file concerns. “Asset” means signature/dimension validation only. No issue noted is not a clean bill of health.

| File | Lines / size | Inspection | Note |
|---|---:|---|---|
| `.github/FUNDING.yml` | 23 | Structural | Configuration/template role inspected; no independent deployment execution. |
| `.github/ISSUE_TEMPLATE/bug_report.yml` | 57 | Structural | Configuration/template role inspected; no independent deployment execution. |
| `.github/ISSUE_TEMPLATE/config.yml` | 11 | Structural | Configuration/template role inspected; no independent deployment execution. |
| `.github/ISSUE_TEMPLATE/data_quality.yml` | 31 | Structural | Configuration/template role inspected; no independent deployment execution. |
| `.github/ISSUE_TEMPLATE/feature_request.yml` | 40 | Structural | Configuration/template role inspected; no independent deployment execution. |
| `.github/PULL_REQUEST_TEMPLATE.md` | 33 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `.github/workflows/ci.yml` | 582 | Focused | Strong matrix/smokes; no dependency-audit gate; fingerprint gate fails fresh install (F6/F7). |
| `.gitignore` | 103 | Structural | Opened for configuration/metadata role; no standalone behavioral assurance. |
| `AGENTS.md` | 724 | Focused | Historical audit rules/anchors; checked against current evidence, not adopted as grades. |
| `AUDIT.md` | 56 | Focused | Older resolutions are useful context but blind/atomic guarantees need rechecking (F1/F2). |
| `CHANGELOG.md` | 228 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `CITATION.cff` | 40 | Structural | Opened for configuration/metadata role; no standalone behavioral assurance. |
| `CODE_OF_CONDUCT.md` | 128 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `CONTRIBUTING.md` | 164 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `Dockerfile` | 25 | Focused | Reproducibility is unlocked; legacy player asset not copied. |
| `LICENSE` | 190 | Structural | Apache-2.0 license text; no legal opinion implied. |
| `METHODOLOGY.md` | 349 | Focused | Broad methodology; F1/F2/F3/F5 undermine several stated guarantees. |
| `NOTICE` | 19 | Structural | Opened for configuration/metadata role; no standalone behavioral assurance. |
| `README.md` | 186 | Focused | Clear task/setup; dependency-audit and blind-guarantee claims overstate current checks. |
| `SECURITY.md` | 94 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `TIMELINE.md` | 1217 | Focused | Historical roadmap/kill list reviewed; stale pending-state material remains. |
| `docs/API.md` | 126 | Focused | Useful endpoint reference; blind-safety claims need F1 fixes. |
| `docs/BENCHMARK_SPEC.md` | 264 | Focused | Explicit rules/limits; version isolation and verification claims need F3/F5/F7 fixes. |
| `docs/CAPACITY.md` | 71 | Focused | Scoped scripted load results, but real-provider throughput conclusion is unsupported. |
| `docs/DEPLOYMENT.md` | 116 | Focused | Useful deployment checklist; version-keyed ratings and PORT wording need correction. |
| `docs/ENVIRONMENT.md` | 88 | Focused | Broad knob reference; some runtime/deployment defaults need synchronization. |
| `docs/LOCAL_DEV.md` | 116 | Focused | Offline workflow clear; engine/package environment not locked. |
| `examples/README.md` | 36 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `examples/minimal_bot.py` | 135 | Structural | Minimal example bot — the smallest thing that can fight in Stickblade Arena. |
| `research/DATA_LICENSE.md` | 106 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `research/ablation_prompt_cost.md` | 61 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `research/balance_matches.csv` | 121 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/balance_report.json` | 249 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/balance_report.md` | 51 | Focused | Publishes flail side asymmetry and uncertainty instead of hiding it. |
| `research/calibration/README.md` | 19 | Focused | Honest: scripted dry run only, not real-provider calibration. |
| `research/calibration/dry-run/audit.json` | 98 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/calibration/dry-run/audit.md` | 37 | Focused | Explicit NOT ACCEPTED verdict; 96/96 results parse and match CSV row count. |
| `research/calibration/dry-run/plan.json` | 1490 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/calibration/dry-run/results.csv` | 97 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/calibration/dry-run/results.jsonl` | 96 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/cross_benchmark_correlation.py` | 430 | Focused | Original snapshots present; optional absent post-pack input changes reproduced analysis (F12). |
| `research/cross_benchmark_correlation_report_2026-08-04.md` | 176 | Focused | Null/underpowered interpretation useful; missing advertised post-pack CSV (F12). |
| `research/export_snapshot_2026-08-04.json` | 1 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/frozen_pack_v1.yaml` | 258 | Structural | Configuration/template role inspected; no independent deployment execution. |
| `research/lb_objective_snapshot_2026-08-04.json` | 1 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/lb_perceived_snapshot_2026-08-04.json` | 1 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/reports/2026-09.md` | 97 | Focused | Explicit scripted model rows; does not establish model capability validation. |
| `research/snapshots/2026-09-09.json` | 1 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `research/superannotate_audit_2026-07-30.md` | 274 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `stickblade-web/.env.example` | 1 | Structural | Opened for configuration/metadata role; no standalone behavioral assurance. |
| `stickblade-web/.gitignore` | 14 | Structural | Opened for configuration/metadata role; no standalone behavioral assurance. |
| `stickblade-web/README.md` | 42 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `stickblade-web/app/dashboard/page.js` | 230 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/data/layout.js` | 5 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/data/page.js` | 129 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/events/page.js` | 207 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/globals.css` | 1405 | Structural | Stylesheet included in passing build; responsive/focus rules present; no visual certification. |
| `stickblade-web/app/history/page.js` | 228 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/layout.js` | 183 | Focused | Fonts/metadata/JSON-LD present; static JSON-LD injection is not user-controlled HTML. |
| `stickblade-web/app/leaderboard/page.js` | 275 | Focused | Multiple rating views; old fetches can overwrite a newer filter selection. |
| `stickblade-web/app/limitations/layout.js` | 5 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/limitations/page.js` | 65 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/methodology/layout.js` | 5 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/methodology/page.js` | 118 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/page.js` | 688 | Focused | Substantial workflow/state orchestration; build passes; browser E2E not run. |
| `stickblade-web/app/replay/page.js` | 214 | Focused | Canvas identity reveal mapping inspected; backend pre-vote leaks remain (F1). |
| `stickblade-web/app/reproducibility/layout.js` | 5 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/reproducibility/page.js` | 90 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/research/layout.js` | 5 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/research/page.js` | 151 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/sitemap.js` | 70 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/status/page.js` | 268 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/tournament/page.js` | 506 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/app/trust/page.js` | 180 | Structural | Route/layout module included in passing production build; no browser E2E assertion. |
| `stickblade-web/components/A11yControls.js` | 96 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/ByokPanel.js` | 198 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/DataQuality.js` | 141 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/DocPage.js` | 170 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/FAQ.js` | 132 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/IntegrityBadge.js` | 128 | Focused | Labels exceed actual backend verification (F3). |
| `stickblade-web/components/JudgePanels.js` | 216 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/LeaderboardTable.js` | 277 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/ModelPicker.js` | 145 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/ModelStatsTable.js` | 117 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/ObjectiveLeaderboardTable.js` | 145 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/OnboardingCard.js` | 84 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/OptionCards.js` | 84 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/RatingTable.js` | 189 | Focused | Disjoint intervals incorrectly grouped in tieBands (F10), reproduced. |
| `stickblade-web/components/ReplayPlayer.js` | 190 | Focused | Useful navigation/debug controls; global IDs and global player lifecycle. |
| `stickblade-web/components/ResultScorecard.js` | 171 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/SampleFight.js` | 118 | Focused | Offline example improves onboarding; no full dialog-focus test performed. |
| `stickblade-web/components/ShareBar.js` | 100 | Focused | Copy/share implemented; iframe output blocked by global framing policy (F11). |
| `stickblade-web/components/ShareButton.js` | 58 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/SharpZonePicker.js` | 225 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/SiteNav.js` | 92 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/TurnTranscript.js` | 198 | Structural | Component imports/lifecycle/accessibility patterns inspected structurally; build passes. |
| `stickblade-web/components/VotePanel.js` | 188 | Focused | Multi-axis/tier UI; production storage does not preserve its full submission (F8). |
| `stickblade-web/components/WaitPanel.js` | 438 | Focused | Real polling and recovery controls; backend ticker-side bug affects hit display. |
| `stickblade-web/empty-polyfills.js` | 12 | Structural | Opened for configuration/metadata role; no standalone behavioral assurance. |
| `stickblade-web/jsconfig.json` | 5 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `stickblade-web/lib/api.js` | 216 | Focused | Central relative-URL helper; no request cancellation/deadline primitive. |
| `stickblade-web/lib/byok.js` | 56 | Focused | Browser-only persistence/masking guards; localStorage carries normal XSS tradeoffs. |
| `stickblade-web/lib/models.js` | 93 | Focused | Friendly-name fallback map; ongoing roster synchronization burden. |
| `stickblade-web/lib/prefs.js` | 89 | Focused | Local preference helpers; SSR-safe guards. |
| `stickblade-web/next.config.mjs` | 216 | Focused | Same-origin proxy and security headers exist; framing conflicts with embeds (F11). |
| `stickblade-web/package-lock.json` | 989 | Structural | npm ci/build pass; locked tree has dependency advisories (F6). |
| `stickblade-web/package.json` | 27 | Focused | Buildable minimal dependency surface; pinned Next 15.3.8 has audit findings (F6). |
| `stickblade-web/public/android-chrome-192x192.png` | 11,890 B | Asset | Header/dimensions checked; no visual-quality rating. |
| `stickblade-web/public/android-chrome-512x512.png` | 59,023 B | Asset | Header/dimensions checked; no visual-quality rating. |
| `stickblade-web/public/apple-touch-icon.png` | 10,874 B | Asset | Header/dimensions checked; no visual-quality rating. |
| `stickblade-web/public/demo_replay.json` | 41524 | Structural | Parsed data/config artifact; structural validity is not evidence validation. |
| `stickblade-web/public/favicon-16x16.png` | 469 B | Asset | Header/dimensions checked; no visual-quality rating. |
| `stickblade-web/public/favicon-32x32.png` | 1,105 B | Asset | Header/dimensions checked; no visual-quality rating. |
| `stickblade-web/public/favicon.ico` | 3,506 B | Asset | Header/dimensions checked; no visual-quality rating. |
| `stickblade-web/public/llms-full.txt` | 340 | Structural | Public crawler/reference text; checked for role and consistency, not live indexing. |
| `stickblade-web/public/llms.txt` | 127 | Structural | Public crawler/reference text; checked for role and consistency, not live indexing. |
| `stickblade-web/public/og-image.png` | 116,908 B | Asset | Header/dimensions checked; no visual-quality rating. |
| `stickblade-web/public/player.js` | 923 | Structural | Runtime script exercised by passing player smoke; full browser/weapon rendering not exhaustively tested. |
| `stickblade-web/public/robots.txt` | 66 | Structural | Public crawler/reference text; checked for role and consistency, not live indexing. |
| `stickblade-web/public/site.webmanifest` | 24 | Structural | Manifest role and referenced tracked icon paths inspected. |
| `stickblade-web/scripts/check-player.mjs` | 101 | Focused | Passes real player execution in a stub DOM, not full browser behavior. |
| `stickblade/DEPLOY.md` | 170 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `stickblade/Dockerfile` | 21 | Focused | Backend-only context; same runtime pinning/legacy asset caveats. |
| `stickblade/README.md` | 177 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `stickblade/ablations.py` | 250 | Structural | State-representation ablations (action-plan §11). |
| `stickblade/anti_gaming.py` | 213 | Focused | Behavioral threshold scanner; side-offset assumption needs weapon-specific attention. |
| `stickblade/arena_page.html` | 332 | Structural | Legacy/template UI; not exercised by Next production build. |
| `stickblade/benchmark.py` | 489 | Focused | Useful spec/provenance; verification overclaims and environment drifts (F3/F7). |
| `stickblade/bots.py` | 297 | Structural | Non-LLM baseline bots for Tier-A #2 (Reviewer #4 + Session #3 LLM #1 |
| `stickblade/brains.py` | 1940 | Focused | Substantial adapters/fallbacks; token snapshots accumulate incorrectly (F9); 47% in main-suite coverage. |
| `stickblade/combat.py` | 142 | Focused | Explicit zone/damage/cooldown logic; event names disagree with live publisher. |
| `stickblade/config.py` | 153 | Focused | Central physics/provider constants; model availability not live-probed here. |
| `stickblade/costs.py` | 269 | Focused | Pure price/rollup tests pass; collection upstream is wrong (F9). |
| `stickblade/data_quality.py` | 352 | Focused | Provider-vs-requested-identity distinction is useful; label is not a substitute for correct accounting. |
| `stickblade/events.py` | 304 | Structural | Recurring events and seasons (action-plan §31). |
| `stickblade/joint_mode.py` | 325 | Structural | Raw Joint Control mode — true Toribash. |
| `stickblade/main.py` | 657 | Focused | Rich decision telemetry; thinking advances physics; F3/F9. |
| `stickblade/moves.py` | 177 | Structural | Macro move library: each action is a keyframe timeline executed over one turn. |
| `stickblade/ragdoll.py` | 300 | Structural | Ragdoll fighter with human-like joint limits, servo muscles and a zoned sword. |
| `stickblade/ratings.py` | 372 | Focused | Tie-aware fit, components and match-unit bootstrap; regression tests pass. |
| `stickblade/record_match.py` | 82 | Structural | Run a headless match and export a browser replay. |
| `stickblade/recorder.py` | 378 | Focused | Compact recording and provenance useful; identity-bearing replay requires redaction (F1). |
| `stickblade/render.py` | 327 | Structural | Toribash-style rendering: dark arena, chunky stickmen, blood, damage numbers. |
| `stickblade/requirements.txt` | 9 | Focused | Unbounded runtime dependency resolution changes frozen fingerprint (F7). |
| `stickblade/security.py` | 159 | Focused | Real limits exist; public diagnostic/tournament accounting and proxy trust need review (F4/F13). |
| `stickblade/server.py` | 2082 | Focused | Highest-risk orchestration/API boundary; F1/F4/F5/F8/F13 and ticker schema mismatch. |
| `stickblade/storage.py` | 1285 | Focused | SQLite regression path passes; version separation and transaction boundary need work (F2/F5). |
| `stickblade/storage_supabase.py` | 1060 | Focused | Read-side harnesses pass; vote idempotency and write/metadata parity fail (F2/F8). |
| `stickblade/supabase_schema.sql` | 384 | Focused | Rating-row RPC/unique vote index exist; no whole-vote transaction or version-keyed Elo (F2/F5/F8). |
| `stickblade/test_audit_fixes.py` | 196 | Focused | Standalone historical-fix checks pass; do not cover newly reproduced faults. |
| `stickblade/test_bow_mobility.py` | 313 | Focused | Standalone ranged-motion/hold-cap harness passes. |
| `stickblade/test_headless.py` | 53 | Focused | Standalone simulation/render harness exits 0. |
| `stickblade/test_model_stats_supabase.py` | 198 | Focused | Standalone fake-REST read aggregation/parity harness passes. |
| `stickblade/test_phases.py` | 123 | Focused | Standalone exit 0 even while schema check prints False; weak assertion enforcement. |
| `stickblade/test_preference_pairs_supabase.py` | 202 | Focused | Standalone fake-REST read aggregation/tier fallback harness passes. |
| `stickblade/tournament.py` | 323 | Structural | STICKBLADE ARENA — Tournament mode. |
| `stickblade/viewer_template.html` | 74 | Structural | Legacy/template UI; not exercised by Next production build. |
| `stickblade/weapons.py` | 379 | Structural | Weapon system: sword, flail, bow. |
| `tests/conftest.py` | 38 | Focused | Headless imports and relaxed test limits; not equivalent to production admission behavior. |
| `tests/test_ablations.py` | 121 | Structural | Regression module in the passing 252-case suite; State ablations (action-plan §11). |
| `tests/test_adversarial.py` | 145 | Structural | Regression module in the passing 252-case suite; Adversarial / anti-gaming tests (action-plan §7). |
| `tests/test_api_schema.py` | 431 | Focused | Real TestClient/SQLite contracts; not real production database/provider testing. |
| `tests/test_benchmark_spec.py` | 158 | Structural | Regression module in the passing 252-case suite; Benchmark specification v1.0 — the ruleset must be complete, stable and |
| `tests/test_blind_identity.py` | 155 | Focused | Top-level/name-only checks miss nested identity leaks (F1). |
| `tests/test_byok.py` | 131 | Structural | Regression module in the passing 252-case suite; BYOK handling: the privacy claim, tested (action-plan §21). |
| `tests/test_calibration_batch.py` | 265 | Structural | Regression module in the passing 252-case suite; tools/run_calibration_batch.py — plan design + acceptance audit. |
| `tests/test_costs.py` | 146 | Focused | Pure rollup coverage useful; no adapter-level cumulative usage regression (F9). |
| `tests/test_data_quality.py` | 270 | Structural | Regression module in the passing 252-case suite; Data-quality labels (next-step priority 2). |
| `tests/test_elo_updates.py` | 192 | Focused | Sequential vote/idempotence tests pass; concurrent production write boundary not covered. |
| `tests/test_events.py` | 217 | Structural | Regression module in the passing 252-case suite; Recurring events (action-plan §31): schedule + standings honesty. |
| `tests/test_export_dataset.py` | 207 | Structural | Regression module in the passing 252-case suite; tools/export_dataset.py — versioned release, whitelist, hashes, verify. |
| `tests/test_physics_regression.py` | 139 | Structural | Regression module in the passing 252-case suite; Physics regression tests (action-plan §26). |
| `tests/test_ratings.py` | 191 | Structural | Regression module in the passing 252-case suite; Bradley-Terry rating model: correctness, not just "it runs". |
| `tests/test_replay_determinism.py` | 148 | Focused | Scripted seeded determinism tests pass; do not prove arbitrary real-provider replay reconstruction. |
| `tools/README.md` | 209 | Structural | Documentation role/headings/cross-file claims inspected; not every external link verified. |
| `tools/audit_frozen_pack.py` | 175 | Structural | Audit tool for the frozen eval pack. |
| `tools/benchmark_report.py` | 497 | Structural | Monthly benchmark report generator (action-plan §29). |
| `tools/export_dataset.py` | 635 | Focused | Allowlisted release tables, manifests and hash verification; release tests pass. |
| `tools/load_test.py` | 225 | Structural | Concurrency load test (action-plan §20). |
| `tools/run_ablation.py` | 183 | Structural | State-representation ablation sweep (action-plan §11). |
| `tools/run_balanced_batch.py` | 183 | Structural | Balanced matchup batch runner (action-plan §4). |
| `tools/run_calibration_batch.py` | 756 | Focused | Balanced plan and acceptance gates; checked-in dry run is not model evidence. |
| `tools/run_frozen_pack.py` | 426 | Focused | Resumable network batch; submit body omits seeded design knobs; calibration tool is more explicit. |
| `tools/run_match.py` | 223 | Structural | STICKBLADE ARENA — one command for the whole core repository. |
| `tools/simcore.py` | 181 | Focused | Reusable headless match bootstrap/runner; deterministic scripted tests pass. |
| `tools/weapon_balance.py` | 285 | Structural | Automated weapon / arena / sharp-zone balance sweep (action-plan §9). |
| `webapp-bt-events-fix.patch` | 326 | Structural | Historical patch artifact; not active application code. |
| `webapp-modelstats-fix.patch` | 353 | Structural | Historical patch artifact; not active application code. |
