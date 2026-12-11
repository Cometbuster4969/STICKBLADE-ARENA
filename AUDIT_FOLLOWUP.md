# Supplied defect audit — verification and remediation

**Session date:** 2026-10-31  
**Working branch:** `arena/e0f85532-stickblade-arena`  
**Base/tip commit:** `9ef866722e42566ad7c51761071f6b12ea6f3e38` plus the saved, uncommitted working-tree changes. No push, merge or deployment performed.

This follows [REMEDIATION_REPORT.md](REMEDIATION_REPORT.md), which records the
preceding **spec 1.1 / 292-test** implementation snapshot. **This report
supersedes its current-version and verification totals.**

## Scope and evidence limitations

The supplied audit targets `main` at `b19db56`, includes December 2026 PR and
production observations, and describes a workspace-access failure. It is not
a measurement of this checkout. Workspace access works here; the current
branch/base above is authoritative for these changes. The supplied live
counts, deployment state, PR history and exact balance correction were
**not independently verified**. Outbound access in this environment does not
include Vercel or Hugging Face deployment hosts. No production traffic,
provider calibration, missing historical data or independent human study is
claimed as completed.

Several reported bugs were already fixed in the preceding remediation;
several others were reproducible and have now been fixed. The table below
separates those cases instead of accepting or dismissing the whole audit.

## Results observed locally

| Check | Result |
|---|---|
| Python suite, real PostgreSQL enabled | **324 passed, exit 0, 89.53 s**; no skips |
| Real PostgreSQL | **18.6**, disposable local native server, not an HTTP mock |
| Production Chromium suite | **6 passed, 14.6 s**, including SSR loading copy and contacts-per-decision display |
| Production frontend build | **Next 16.5.1 / React 19.2.9**, successful |
| JavaScript interval regressions | **5 passed** |
| Player smoke | Successful, **538 draw calls**, HTML sink writes prohibited |
| npm dependency audit | **0 known findings**, including development dependencies |
| Pinned Python runtime audit | **38 dependencies, 0 known advisories**; preceding research-lock audit is historical, not re-run in this follow-up |
| Configured Bandit medium/high gate | **0 findings**; existing B101/B404/B608 exclusions retained |
| Coverage | **69%** configured tree; **73.1%** excluding standalone `test_*.py` harness files |
| New shared metric formulas | **97%** coverage; data-quality classification **96%**; Supabase adapter **83%** |
| CI configuration | YAML parses; **10 jobs**, including required container/reference-parity smoke gate; remote workflow unexecuted |
| Compile / whitespace | Python compileall and `git diff --check` pass |

Audits are point-in-time advisory checks, not a guarantee of no unknown
vulnerabilities. Browser API traffic targets a disposable local backend.
The Playwright configuration now rejects a build whose API rewrite targets
the public deployment (`stickblade-web/playwright.config.mjs:6`). The first
follow-up browser attempt used a production-default proxy target and failed
on blocked outbound requests; it was corrected and the local-only run
above passed. No failed run is counted as successful evidence.

## Disposition of all supplied findings

| # | Verification against this branch and action | Principal source / evidence |
|---|---|---|
| **1** | **Confirmed, fixed.** Empty actual provider/model identity now produces `unidentified`, never an affirmative scripted label. Requested model IDs are not substituted for actual model identity. Summaries, exports, row chips and status expose unknown counts/share; an empty dataset has `no_data`. | `stickblade/data_quality.py:125`, `:143`, `:302`; 12 missing-identity regressions in `tests/test_audit_followup.py` |
| **2** | **Unsupported balance inference confirmed; live deployment allegation unverified.** Removed the hardcoded flail causal claim. `/api/weapons` reads `published_balance` from the bundled JSON reference. Verdicts are **withdrawn**, with null rate/CI/N until a defensible rerun. Both Dockerfiles bundle the reference. | `stickblade/weapons.py:34`; `stickblade/server.py:1142`; `research/balance_report.json`; API/reference parity test |
| **3** | **Earlier write-time provenance downgrade already removed; row-level stamping now fixed.** Versions derive from the actual voted, eligible backing match set per cell. Missing versions yield null/empty arrays; mixed sets are explicit; `rating_provenance_complete` compares backing N to Elo N. Current fingerprint is a storage filter, not permission to invent a match version. | `stickblade/server.py:1548`; missing-version regression |
| **4** | **Confirmed, fixed.** Strict is the public/engine default. Every policy excludes fallback from Elo and preference fits. SQLite and PostgreSQL transaction guards independently reject Elo updates even if an imported row falsely says eligible. The vote remains auditable and reveals the replay; it does not move the rating. | `stickblade/benchmark.py:387`; `stickblade/storage.py:719`; `stickblade/supabase_schema.sql`; three policy regressions and real PostgreSQL bypass test |
| **5** | **Already fixed before the supplied audit.** One atomic `record_match_vote` RPC and SQLite transaction claim/store the vote, update Elo, and reveal together. No swallowed vote-insert error followed by an Elo fallback. Re-tested duplicate/reversed-pair races and rollback on real PostgreSQL. | `stickblade/storage_supabase.py:365`; `stickblade/storage.py:719`; `tests/test_postgres_transactions.py` |
| **6** | **Confirmed, fixed.** Default frontend cell is sword/tip/macro/normal/non-blindfolded. Unfiltered or partially filtered Elo returns separate cell rows, not an implicit average. Explicit API `pooled=true` labels the exploratory average, uses `blindfolded: "mixed"`, and is never eligible. Multi-cell row keys and visible labels include all axes. | `stickblade/storage.py:986`; `stickblade/storage_supabase.py:514`; `stickblade-web/app/leaderboard/page.js:75`; `LeaderboardTable.js:199` |
| **7** | **Confirmed, fixed.** API publishes `contacts_per_decision`; old `hit_rate` remains a deprecated non-probability alias. Drill-down displays `2.13× contacts/decision`, not `213%`. A missing denominator is null. Degraded-match counts now use fallback matches, not fallback-turn fraction multiplied by matches. | `stickblade/model_metrics.py:28`; `stickblade-web/components/LeaderboardTable.js:115`; production-browser fixture |
| **8** | **Confirmed, minimum fix shipped.** Initial server HTML is neutral “Loading ratings for this cell…” on both pages. Loading, successful-empty, and failure are distinct states. Leaderboard has a neutral noscript API pointer. **Actual rows are still client-fetched:** this is not a claim that full server-rendered/indexable ratings or JSON-LD were implemented. | `stickblade-web/components/LeaderboardTable.js:144`; initial-HTML browser assertions |
| **9** | **Core defect already fixed; contract strengthened.** Supabase has the durable metrics RPC. Added an explicit analytics/voting Protocol and signature checks. Missing/failed support reports `available: false` and `unsupported`/`unavailable`, not an empty healthy object; status database component becomes unknown. Null ratios with no denominator can still be legitimate. | `stickblade/storage_supabase.py:287`; `stickblade/storage_contract.py`; `stickblade/server.py:980` |
| **10** | **Scope annotation corrected and tested.** Metric rows and their per-model quality counts now use exactly the same filtered, metric-bearing population. Elo quality is per cell and voted eligible backing set. Global quality intentionally includes all publicly released finished rows; it is not interchangeable with metric-only or voted-only counts. Population semantics are explicit in `docs/API.md`; missing quality queries report unavailable, not no data. | `stickblade/server.py:1472`, `:1798`; endpoint population/count regression |
| **11** | **Confirmed, fixed.** Physics win score now uses `(wins + .5*draws)/known_results`, consistent with the vote-score formula but with engine rather than human outcomes. Publish separately named decisive win rate, bounds, and formulas. UI distinguishes the vote score from physics metrics. | `stickblade/model_metrics.py:17`, `:28`; `docs/API.md` |
| **12** | **Confirmed, fixed.** Both backends now use the same metric implementation. Objective wins use engine `winner_side`, not damage comparison. Missing outcomes are counted as unknown instead of fabricated losses/draws. Regression deliberately gives the declared winner less damage. | `stickblade/model_metrics.py:28`; engine-outcome regression |
| **13** | **Accounting fixes already present; null-budget ambiguity fixed.** Per-decision usage deltas, failed-attempt usage and completeness flags remain tested. Unset/legacy-zero/non-finite limits publish null. **Historical missing token usage cannot be safely backfilled**, and reported spend remains a lower bound when incomplete. | `stickblade/costs.py:199`; `tests/test_remediation.py`; budget-null regression |
| **14** | **Confirmed analytical ceilings fixed.** Objective/model metrics, quality, Elo and preference reads page to exhaustion with stable ordering, short-page handling, repeated-page failure and bounded vote URL chunks. Explicit exports disclose truncation in JSON or CSV/JSONL headers; the dataset tool refuses known-truncated inputs. Reads are **not transactional snapshots**: freeze writes for releases. | `stickblade/storage_supabase.py:50`, `:75`; `stickblade/server.py:1892`; paging and export-limit tests |
| **15** | **Confirmed, fixed.** Elo `eligible` means sufficient voted N **and** real-provider per-cell evidence status, never the former unrelated five-vote floor. Explicit pooled rows remain ineligible. Evidence/status chips remain visible; eligibility is a data gate, not independent scientific validation. | `stickblade/server.py:1548`; six-vote/missing-provenance and pooled-row regressions |
| **16** | **Live drift not verified or repaired by deployment.** Added build SHA + fingerprint to version/catalogue endpoints and a blocking image-boot/reference-parity CI job. Docker needs `--build-arg BUILD_SHA=<revision>`. The job is configured, **not remotely executed**, and does not itself deploy or prove production equality. | `stickblade/server.py:748`, `:1142`; `.github/workflows/ci.yml:624`; both Dockerfiles |
| **17** | **Unverified operational observation, not a code metric we can repair by inventing traffic.** Durable fallback/failure thresholds now have a tested storage source. No provider runs, user votes, operator alert delivery or increased adoption were manufactured. | durable metrics/RPC tests; production adoption remains an external gate |
| **18** | **Confirmed, fixed with explicit units.** Positive match-side latency means are averaged over `latency_samples`, not all matches. Missing/zero samples do not dilute the mean; no samples produces null. This is not falsely described as a call-weighted provider mean. | `stickblade/model_metrics.py:28`; zero/positive-latency regression |
| **19** | **Confirmed, fixed.** `matches` counts distinct fights per model; separate `side_appearances` and `self_play_matches` expose their units. A model facing itself contributes one draw, not two independent skill results. | `stickblade/model_metrics.py:28`; self-play regression |
| **20** | **Confirmed, fixed.** Preference rates include Wilson bounds, voted N and `preference_provisional`; the metrics table displays the uncertainty/N/provisional label. An n=1 score of 1.0 is no longer presented as settled. | `stickblade/model_metrics.py:17`, `:28`; n=1 preference regression |
| **21** | **Confirmed, fixed.** Per-model quality counters count a self-play model once per fight, and board eligible counts count match rows once. Effective eligibility excludes fallback while a separate stored-flag/silent-fallback diagnostic detects inconsistent imported records under any policy. | `stickblade/data_quality.py:143`, `:188`, `:302`; self-play/eligibility regressions |
| **22** | **Current docs updated; external PR status unverified.** README, API/spec/deployment/research docs and timeline describe spec 1.2 and current local evidence. Historical test counts are labelled snapshots, not rewritten into fake current validation. No unrelated PR was closed or merged. | this report; `docs/API.md`; `TIMELINE.md` |

### Why the supplied balance replacement was not copied

The checked-in `research/balance_matches.csv` has 120 rows: 24 per weapon.
The full recorded configuration key (seed, weapon, sharp, arena, mode,
model slots, match length, fingerprint) is distinct for all 24 rows per
weapon. This does **not** prove 24 statistically independent experiments;
it does mean the supplied 15-distinct-fight denominator and replacement
percentages cannot be justified simply by deduplicating that key in this
checkout. No stable replay IDs or externally verified corrected release
were available to establish the claimed replacement.

Further, alternating canvas sides while rotating sharp zones can confound
side assignment and configuration. A Wilson interval excluding .5 does not
by itself establish that physics, rather than model/zone/sampling effects,
caused an outcome. The old artifact remains archived with a withdrawal
warning; its numbers are not silently rewritten or published as current.

### Intentional comparability cutover

- Benchmark **1.2**, physics **1.0**, prompt **2**, Pymunk **7.3.1**.
- Current fingerprint **`b0efa5eaafab`**. Previous spec 1.1 fingerprint
  **`ba825807a28c`** and older pools remain separate. No historical rows,
  votes or Elo values were relabelled to create current-spec evidence.
- All-policy fallback exclusion and strict default are intentional protocol
  changes. Both vote paths enforce the new safety rule; a full Supabase
  schema migration is required before upgrading the backend.
- Crossing 30 real-provider matches is **not** the entire distance to model
  validation. The summary now separates `model_data_sufficient` from
  `model_conclusions_validated`, which remains false. Independent calibration,
  human agreement, power/design justification, and reproducibility remain
  requirements in `research/VALIDATION_STATUS.md`.

## Reproduce and deploy safely

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install --require-hashes -r stickblade/requirements.lock
.venv/bin/pip install -r requirements-dev.txt

# Point only at a disposable DB literally named stickblade_test.
STICKBLADE_TEST_POSTGRES=postgresql://arena@127.0.0.1:55432/stickblade_test \
  SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy \
  .venv/bin/python -m pytest tests -q --cov=stickblade

cd stickblade-web
npm ci
npx playwright install --with-deps chromium
BACKEND_ORIGIN=http://127.0.0.1:8000 npm run build
PYTHON=../.venv/bin/python npm run test:e2e
npm test
npm run check:player
npm audit
```

The previous browser command must build with the local proxy target;
Playwright now refuses an image configured to reach the public deployment.
Ports 8000/3000 must be free. No provider keys are needed.

Before production rollout: back up and apply the full SQL migration; build
with an explicit revision; run the container smoke gate; deploy backend and
frontend; verify the live version/fingerprint/reference/health responses
through both origins. **Docker execution, remote CI, hosted Supabase +
Storage, production redeployment and external research validation remain
unverified here.** A green local suite does not prove a deployed revision.
