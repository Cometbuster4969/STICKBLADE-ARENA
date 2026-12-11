# Research validation status — 2026-11-01

**No prospective real-provider benchmark-validity claim is accepted.** Code
correctness, a passing browser test and a scripted dry run are not evidence
that rankings measure language-model tactical ability.

## What can be reproduced

- Original 2026-08-04 analysis from **467** exported match rows, **36**
  perceived leaderboard rows and **22** objective snapshot rows. Re-run on
  Python 3.11:
  ```bash
  python3 -m venv .research-venv
  . .research-venv/bin/activate
  pip install --require-hashes -r research/requirements.lock
  python research/cross_benchmark_correlation.py
  ```
  Executed successfully during remediation. The script explicitly selects
  the original population; merely finding an optional CSV on disk no longer
  silently changes the analysis. These are historical, uncontrolled data,
  not prospective validation of current spec 1.2.
- The checked-in 96-row scripted calibration dry run is infrastructure
  evidence only, **NOT ACCEPTED** as real-provider calibration. Its original
  version stamps are preserved, not rewritten to current versions.
- New recorded-action replays can be deterministically reconstructed on the
  pinned runtime. `tests/test_remediation.py` exercises sword, bow, flail,
  joint mode, variable thinking-phase waits and tampering. This validates
  reconstruction machinery, not provider outputs or construct validity.

## Missing input and withdrawn claims

`research/frozen_pack_v1_results.csv` is **not in this checkout**. Historical
post-pack completion/cost/sample-size/correlation assertions cannot be
independently reproduced. They are retained with warnings in the historical
report, not presented as accepted current findings. To require the missing
input explicitly:

```bash
python research/cross_benchmark_correlation.py --include-frozen
# exits nonzero: Missing frozen-pack input
```

A new run is a **new dataset**, not a replacement fabricated to match an old
result. Preserve its timestamps, versions, provider responses, exclusions and
hashes; do not overwrite archival snapshots.

## Current comparability boundary

- Benchmark **1.2**, physics rules **1.0**, prompt **2**, **Pymunk 7.3.1**.
- Fingerprint **`b0efa5eaafab`**. The spec explicitly includes fingerprint in
  the seven-axis rating key. Legacy `ba825807a28c` (spec 1.1), `0330fdac94ab`, `09de66effd02` and
  `029281ed627a` must not be pooled with current results.
- Both stores isolate Elo, preference pairs, objective metrics and quality
  queries by fingerprint. Historical exports keep their recorded prompt
  version. Public model-attributed aggregates exclude unrevealed blind
  matches; authorized offline analysis can use full admin exports.
- The first final vote reveals a match **globally**. This is not a per-visitor
  blind study, and one vote per match cannot measure inter-rater reliability.
- Self-declared expert/casual labels are metadata, not validated expertise.
  Pooled and tier-filtered views must be explicitly identified.

## Evidence still needed for a defensible high research rating

1. A predeclared current-spec calibration plan, with balanced sides/seeds,
   adequate model/provider coverage and all exclusions retained.
2. Actual provider-backed runs with spend limits, usage coverage and failure
   reporting. No secrets belong in the repository or browser bundle.
3. An independent repeated-rating panel/track, with consent, blinded
   assignments, a stated agreement statistic and uncertainty. The existing
   one-final-vote product cannot provide this by itself.
4. Power/sample-size justification, holdout or replication, and analysis
   addressing selection bias, provider latency and multiple comparisons.
5. A versioned, hashed dataset release and an independently reproduced
   analysis. Historical or non-significant correlations are not proof of
   zero correlation, equivalence or distinct constructs.

These are real experiments and external evidence, not numbers that can be
honestly produced by changing code or assigning every rubric cell 9/10.


The supplied audit's ≥30-match gate is necessary but not sufficient. API
`model_data_sufficient` describes only the sample floor;
`model_conclusions_validated` remains false pending independent evidence.
The historical weapon-balance inference is withdrawn; published API verdicts
come from `balance_report.json.published_balance`, not the archived estimates.
See [audit follow-up](../AUDIT_FOLLOWUP.md).
