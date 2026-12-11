# Audit remediation report

**Date:** 2026-10-31  
**Branch:** `arena/e0f85532-stickblade-arena`  
**Baseline:** `9ef866722e42566ad7c51761071f6b12ea6f3e38`, reviewed in
[PROJECT_REVIEW.md](PROJECT_REVIEW.md). Changes are saved locally on this
branch; no production deployment, push, merge or release was performed.

> **Superseded implementation snapshot:** This report records the preceding
> spec 1.1 / 292-test state. See [AUDIT_FOLLOWUP.md](AUDIT_FOLLOWUP.md) for
> spec 1.2, 324 tests, additional fixes and current limitations.

## Bottom line

The verified implementation defects have fixes and regression coverage.
Unsupported research assertions have been corrected rather than replaced
with invented experiments. **“Every metric is 9+” has not been established.**
A passing implementation cannot manufacture independent human evaluation,
real-provider calibration, a missing historical dataset or a deployed
integration test.

### Final verification

| Gate | Observed result |
|---|---|
| Python regression suite | **292 passed**, exit **0**, including real PostgreSQL tests |
| PostgreSQL engine | **18.6**, local native server, not a mock/in-memory imitation |
| Concurrent duplicate vote | **32 sessions → 1 vote / 1 rating update** |
| Competing reversed model pairs | **40 distinct votes**, no lost counters/deadlocks |
| SQLite duplicate vote | **24 independent storage instances/connections → 1 vote** |
| Failure injection | PostgreSQL and SQLite roll back vote, Elo and reveal flag together |
| Database migration | Fresh install, idempotent rerun, legacy-rating preservation, RPC privileges pass |
| Production Chromium browser tests | **4 passed**: mobile fight creation; blind replay/vote/reveal/reload; filters/headers; HTML injection regression |
| Frontend interval tests | **5 passed**, including disjoint intervals and a wide bridging interval |
| Replay player smoke | Pass, **538** draw calls; rejects HTML sink writes |
| Next production build | Pass, **Next 16.4.3 / React 19.2.9** |
| npm audit | **0** known findings, including development dependencies |
| Hashed Python runtime + research audits | **44 dependencies, 0** known advisories |
| Bandit configured medium/high gate | **0** findings; existing B101/B404/B608 exclusions retained |
| Compile / whitespace | Python compileall and `git diff --check` pass |
| Current spec gate | **1.1 / physics 1.0 / prompt 2 / Pymunk 7.3.1 / `ba825807a28c`** |
| Deterministic reconstruction CLI | Stored actions + thinking steps reproduce **identical frames and events** |
| Historical analysis | Original-only **467-row** snapshot runs; missing explicitly requested post-pack input fails |

Dependency audits are point-in-time checks, **not a guarantee of no unknown
vulnerabilities**. PostgreSQL was obtained through the npm-distributed
embedded-postgres binary package; tests execute real PostgreSQL transactions.
Local browser testing used packaged Chromium, with no provider requests.

**Coverage (preceding 291-test instrumented run):** 68% across the configured `stickblade/` tree, **72.1%** when
standalone test scripts are excluded. Supabase adapter coverage rose from
0% to **74%**; privacy serialization is **100%**, offline replay verifier
**88%**, SQLite **80%**, server **74%**. This is a substantial improvement,
**not** a claim of 90% coverage or exhaustive testing. MockTransport adapter
checks and standalone parity fixtures are explicitly **not live Supabase**.

## Finding-by-finding changes

| Audit | Remediation | Principal evidence |
|---|---|---|
| **F1 — blind identity leakage** | Central allowlisted replay serialization; generated prose/quips and identity-bearing telemetry withheld before reveal. Status removes model/provider identities. Public export and model-attributed aggregates exclude unrevealed blind matches; filtering occurs before the row limit. Admin full replay/export is explicit. | `stickblade/privacy.py`; `tests/test_remediation.py`; production browser flow |
| **F2 — duplicate/non-atomic voting** | SQLite uses one `BEGIN IMMEDIATE` for claim/vote/Elo/reveal flag. Supabase uses one `record_match_vote` RPC with a locked match, canonical rating insert/lock order and idempotent retries. Removed the old Elo-only RPC and unsafe Python fallback. Errors surface; rollback is tested. | `storage.py`, `storage_supabase.py`, `supabase_schema.sql`; real PostgreSQL race/rollback tests |
| **F3 — false replay verification** | Exact benchmark/physics/prompt/fingerprint compatibility; ordered complete action logs; finite bounded HP checks. API/UI label structural checks honestly. New logs record thinking-phase steps, and an offline verifier actually reconstructs physics without calling providers. | `benchmark.py`, `main.py`, `replay_verifier.py`, `tools/verify_replay.py`; joint/weapon/wait/tamper regressions |
| **F4 — diagnostics and forged IPs** | Admin-gated provider diagnostics/error logs; constant-time token comparison. Forwarding headers ignored unless the socket peer belongs to explicitly trusted CIDRs and one header is configured. XFF walks right-to-left; Docker disables uvicorn's implicit proxy rewriting. | `security.py`; spoofed-header/trusted-chain/admin regression cases |
| **F5 — mixed-version ratings/exports** | Seven-key Elo schema includes fingerprint. Current Elo, preference pairs, objective metrics and quality queries use one fingerprint. Preserve historical prompt versions on export. Legacy mixed ratings remain `legacy-unversioned`, never relabelled as current. Dataset releases reject mixed-fingerprint rating refits before creating output; `--spec-fingerprint` explicitly selects one pool. | Version-isolation tests for SQLite, Postgres migration and Supabase adapter |
| **F6 — vulnerable frontend tree** | Upgraded to Next 16.4.3 and React 19.2.9; refreshed lock; blocked dependency audits in CI. Production CSP no longer permits unsafe-eval. Node policy is supported 22/24 LTS, not EOL Node 20. | npm audit 0; production build/browser/header tests |
| **F7 — drifting physics/CI fingerprint** | Hashed transitive runtime lock, Pymunk pinned at 7.3.1, locks used by Docker/CI. Intentional benchmark **1.1** cutover documents fingerprint in the rating key; exact current hash asserted in CI. | Spec assertion; hashed install; deterministic reconstruction |
| **F8 — storage contract gaps** | Supabase persists evaluator tier, all axes/confidence, token counters and usage completeness; complete export projection (including CSV/dataset usage-completeness fields); durable metrics RPC matches SQLite, including the corrected 24-hour failure-rate denominator. Removed write-time schema downgrades and the vote TypeError fallback. | Real DB metrics parity; HTTP MockTransport contracts; historical parity harnesses in pytest |
| **F9 — usage overcounting** | Sum per-decision deltas across unique primary/buddy brains, including failed-but-reported attempts; do not repeatedly add lifetime counters. Bind worker closures so timed-out threads cannot write into another attempt's result. Track incomplete/late usage conservatively. | Multi-turn, billed-failure, buddy and incomplete-cost regressions |
| **F10 — incorrect tie bands** | Connected components of the CI-overlap graph, ordered independently of rating rank. Missing intervals do not become universal ties. UI does not call overlap a pairwise significance/equivalence result. | Five JavaScript interval regressions |
| **F11 — broken iframe sharing** | Removed iframe embed offer; keep share links and anti-framing headers. Share links use the actual site origin. | Browser test confirms no embed control and retained CSP/XFO |
| **F12 — absent research input/unsupported claims** | Missing frozen-pack data explicitly disclosed. Withdraw post-pack claims as current evidence; preserve archival text with warnings. Dataset inclusion is explicit, with failure on an absent required file. Original analysis has its own hashed environment. | `research/VALIDATION_STATUS.md`; successful original analysis and failing missing-input invocation |
| **F13 — tournament admission/spend** | Reserve size−1 match slots from both hourly/global quotas; atomic all-or-neither reservation; bound tournament queue; serialize admission/enqueue across both creation routes. Queue weighting conservatively counts pending tournament work. | Admission/quota regressions; source route uses 3/7-slot reservation |

### Additional fixes found during iteration

- **Shared replay page discarded optional vote metadata:** replaced its
  obsolete vote form with the common component and forward all axes,
  confidence and evaluator tier. Browser test inspects the actual POST body.
- **Replay result used an HTML sink:** replaced `innerHTML` with `textContent`.
  Browser regression injects an `<img onerror>` string and confirms it remains
  text. Player smoke fails if an HTML sink is introduced.
- **Vote eligibility race at completion:** persist provenance/eligibility
  before `status=done` permits a vote. Replay files use atomic replacement.
- Fixed live attacker name → canvas side mapping, stale leaderboard response
  races, and post-vote retrieval of full replay reasoning.
- Corrected the capacity document: provider waits **reduce**, not increase,
  throughput with the current synchronous match worker.
- Both root-context Dockerfiles now include the legacy player asset and use
  the hashed dependency lock. Actual Docker execution remains unverified.
- Standalone phase harness no longer prints a failed schema check while
  reporting success; standalone regression harnesses run in pytest.

## Intentional compatibility and deployment changes

1. **Apply the complete `stickblade/supabase_schema.sql` before upgrading.**
   Back up first. Migration is transactional, takes a schema advisory lock,
   preserves legacy ratings, installs/restricts the RPC and reloads PostgREST's
   schema cache. Missing migrations fail closed; there is no unsafe downgrade.
2. **New benchmark version:** 1.1. The fingerprint is **`ba825807a28c`**.
   Physics rules remain 1.0 and prompt 2; runtime engine is explicitly pinned.
   The previous `0330fdac94ab` / `09de66effd02` / `029281ed627a` pools are
   not interchangeable with this spec. Historical data is not rewritten.
3. **Blindness is global per match, not per visitor.** The first final vote
   reveals the record for everyone. Pinned blind assignments, provider
   diagnostics and unrevealed research export/replay require admin access.
   Research runners read `STICKBLADE_ADMIN_TOKEN` from their environment;
   never put it in frontend code or commit it.
4. **One application worker per instance.** Quotas and queues are in-memory;
   distributed or restart-durable admission is not implemented. Configure
   trusted proxy peers explicitly or keep forwarding headers ignored.
5. **Browser calls default to same origin.** Configure `BACKEND_ORIGIN` when
   building the frontend. Node 22.14+ or Node 24 LTS is the package policy.
6. Usage counters cover reported decision attempts, not a reconciled invoice.
   Late/absent usage, quip/commentator overhead and mixed buddy-model prices
   prevent claiming exact provider cost. Incomplete counters are labelled.

## Re-run the main gates

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install --require-hashes -r stickblade/requirements.lock
pip install -r requirements-dev.txt

# Disposable PostgreSQL ONLY; tests refuse a database not named stickblade_test.
export STICKBLADE_TEST_POSTGRES='postgresql://USER:PASSWORD@HOST:5432/stickblade_test'
SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy python -m pytest tests -q
# Without this DSN, the 8 PostgreSQL cases skip rather than pretending to pass.

pip-audit --disable-pip --no-deps -r stickblade/requirements.lock -r research/requirements.lock

cd stickblade-web
npm ci
npm audit
npm test
npm run check:player
BACKEND_ORIGIN=http://127.0.0.1:8000 npm run build
npx playwright install chromium
npm run test:e2e
```

The browser tests start disposable local backend/frontend servers and never
call providers. Ensure ports 8000/3000 are unused. The GitHub Actions workflow
now includes blocking database, browser, dependency-audit and historical
analysis/input-contract gates. **The remote workflow/matrices were not run
from this sandbox**; local passing tests are not a fabricated green CI check.

## What prevents claiming every metric is 9+

- No live Supabase/PostgREST + object Storage end-to-end deployment test.
  SQL correctness is substantially better tested; that does not validate
  credentials, HTTP routing, platform limits or operational deployment.
- No Docker build/run or remote Python/Node matrix execution in this sandbox.
- Coverage remains 72.1% runtime-only; provider adapters/rendering/standalone
  tournament UI still have substantial gaps. `server.py` remains large, and
  scheduling/admission is not a durable distributed service.
- No new real-provider calibration, independent human agreement study,
  prospective power justification or independently reproduced current-spec
  dataset release. The missing historical frozen-pack results were not
  recoverable from this checkout and were **not fabricated**.

See [research/VALIDATION_STATUS.md](research/VALIDATION_STATUS.md) for the
experiment requirements. These are explicit remaining acceptance gates,
not excuses to quietly turn an unverified score into 9/10.

## Upstream sources consulted

- [PostgREST transaction model](https://github.com/PostgREST/postgrest/blob/main/docs/references/transactions.rst): one request executes in one transaction; use one mutating RPC for the complete claim/vote/rating operation.
- [PostgreSQL concurrency/MVCC documentation](https://github.com/postgres/postgres/blob/master/doc/src/sgml/mvcc.sgml): locking, READ COMMITTED re-evaluation and concurrent write behavior.
- [Next 16.4.3 upstream release](https://github.com/vercel/next.js/releases/tag/v16.4.3), npm version/advisory metadata and actual npm audit output. The attempted Next 15 patch still had advisories; the final 16.x tree audits cleanly.
- [Node release schedule](https://github.com/nodejs/Release/blob/main/schedule.json): Node 20 ended support 2026-04-30; use the supported Node 22/24 policy.
- PyPI release/dependency metadata, hashed resolution and pip-audit for the frozen Python runtime and analysis environment.
