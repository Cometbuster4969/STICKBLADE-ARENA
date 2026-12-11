"""Regression evidence for the supplied deployment audit, against this branch.

No live deployment/provider claims: SQLite/TestClient + pure functions here;
PostgreSQL and HTTP adapter paging tests live in their dedicated suites.
"""

import json
from pathlib import Path

import pytest

import benchmark as B
import data_quality as DQ
from model_metrics import aggregate_metrics
from storage import LocalStorage


def row(**changes):
    rec = dict(
        id="one",
        created=1,
        status="done",
        model_a="model/a",
        model_b="model/b",
        flip=False,
        sharp="tip",
        weapon="sword",
        mode="macro",
        arena="normal",
        blindfolded=False,
        blind=False,
        voted=True,
        model_used_a="model/a",
        model_used_b="model/b",
        provider_used_a="groq",
        provider_used_b="openrouter",
        ranking_eligible=True,
        fallback_used=False,
        fallback_policy="strict",
        benchmark_version=B.BENCHMARK_VERSION,
        spec_fingerprint=B.SPEC_FINGERPRINT,
        physics_version=B.PHYSICS_VERSION,
        prompt_version=2,
        turns=4,
        damage_dealt_a=10,
        damage_dealt_b=100,
        hits_landed_a=51,
        hits_landed_b=1,
        hits_attempted_a=24,
        hits_attempted_b=2,
        latency_ms_a=300,
        latency_ms_b=0,
        winner_side="a",
        method="points",
    )
    rec.update(changes)
    return rec


@pytest.mark.parametrize(
    "column", ["provider_used_a", "provider_used_b", "model_used_a", "model_used_b"]
)
@pytest.mark.parametrize("missing", [None, "", "  "])
def test_missing_actual_identity_is_never_asserted_scripted(column, missing):
    r = row(**{column: missing})
    assert DQ.classify_match(r)["evidence"] == "unidentified"
    summary = DQ.summary([r])
    assert summary["unidentified_share"] == 1
    assert summary["scripted_matches"] == 0
    assert summary["model_conclusions_validated"] is False
    assert DQ.rollup_models([r])["model/a"]["evidence"] == "unidentified"


def test_empty_dataset_is_not_asserted_scripted_or_validated():
    s = DQ.summary([])
    assert s["evidence_level"] == "no_data"
    assert s["infrastructure_validated"] is False
    assert DQ.model_record({}, "bot:pro")["evidence"] == "unidentified"


def test_engine_outcomes_contacts_latency_and_preference_uncertainty():
    rows = [row(), row(id="two", winner_side="draw", latency_ms_a=0)]
    a = {r["model"]: r for r in aggregate_metrics(rows, {"one": "a"})}["model/a"]
    assert (a["wins"], a["draws"], a["win_rate"], a["decisive_win_rate"]) == (
        1,
        1,
        0.75,
        1,
    )
    assert a["contacts_per_decision"] == 2.125  # not 213% accuracy
    assert (a["latency_ms_mean"], a["latency_samples"]) == (300, 1)
    assert a["voted_matches"] == 1 and a["preference_rate"] == 1
    assert a["preference_rate_lo"] < 1 and a["preference_provisional"]
    b = {r["model"]: r for r in aggregate_metrics(rows)}["model/b"]
    assert b["latency_ms_mean"] is None and b["latency_samples"] == 0
    assert b["preference_rate"] is None


def test_self_play_counts_one_fight_and_exposes_side_units():
    r = row(model_b="model/a", model_used_b="model/a")
    rec = aggregate_metrics([r], {"one": "a"})[0]
    assert rec["matches"] == 1 and rec["side_appearances"] == 2
    assert (rec["wins"], rec["losses"], rec["draws"]) == (0, 0, 1)
    assert rec["voted_matches"] == 1 and rec["preference_rate"] == 0.5
    q = DQ.rollup_models([r])["model/a"]
    assert (
        q["matches"] == q["real_provider_matches"] == q["ranking_eligible_matches"] == 1
    )


@pytest.mark.parametrize("policy", B.FALLBACK_POLICIES)
def test_any_fallback_cannot_update_elo_even_if_stored_eligible(tmp_path, policy):
    store = LocalStorage(str(tmp_path))
    mid = store.create_match("model/a", "model/b", ["tip"], fallback_policy=policy)
    with store._conn() as c:
        c.execute(
            "UPDATE matches SET status='done',fallback_used=1,ranking_eligible=1 WHERE id=?",
            (mid,),
        )
    result = store.record_vote(mid, "a")
    assert result["ranking_excluded"] is True
    assert store.leaderboard() == []
    assert len(store.export_matches()[0]["votes"]) == 1
    assert DQ.classify_match(row(fallback_used=True, fallback_policy=policy))[
        "silent_fallback"
    ]


def test_api_metric_quality_counts_use_the_same_population(tmp_path, monkeypatch):
    import server
    from fastapi.testclient import TestClient

    store = LocalStorage(str(tmp_path))
    monkeypatch.setattr(server, "store", store)
    records = [
        row(),
        row(id="two", arena="ice"),
        row(id="old-no-metrics", damage_dealt_a=None),
    ]
    for r in records:
        mid = store.create_match(
            r["model_a"], r["model_b"], [r["sharp"]], blind=False, arena=r["arena"]
        )
        r["id"] = mid
        with store._conn() as c:
            values = {k: v for k, v in r.items() if k != "id"}
            c.execute(
                "UPDATE matches SET "
                + ",".join(k + "=?" for k in values)
                + " WHERE id=?",
                (*values.values(), mid),
            )
    client = TestClient(server.app)
    for endpoint in ("/api/model_stats", "/api/leaderboard/objective"):
        response = client.get(endpoint, params={"arena": "normal"})
        assert response.status_code == 200
        payload = response.json()
        rs = payload["rows"] if isinstance(payload, dict) else payload
        for rec in rs:
            q = rec["data_quality"]
            assert q["matches"] == rec["matches"] == 1
            assert (
                sum(
                    q[k]
                    for k in (
                        "real_provider_matches",
                        "mixed_provider_matches",
                        "scripted_matches",
                        "unidentified_matches",
                    )
                )
                == rec["matches"]
            )
        assert next(r for r in rs if r["model"] == "model/a")["wins"] == 1


def test_no_implicit_pooling_and_no_invented_row_version(tmp_path, monkeypatch):
    import server
    from fastapi.testclient import TestClient

    store = LocalStorage(str(tmp_path))
    monkeypatch.setattr(server, "store", store)
    for arena in ("normal", "ice"):
        mid = store.create_match(
            "model/a", "model/b", ["tip"], blind=False, arena=arena
        )
        with store._conn() as c:
            c.execute(
                "UPDATE matches SET status='done',benchmark_version=NULL,physics_version=NULL,prompt_version=NULL WHERE id=?",
                (mid,),
            )
        store.record_vote(mid, "a")
    client = TestClient(server.app)
    rs = client.get("/api/leaderboard").json()
    assert len(rs) == 4
    for rec in rs:
        assert not rec["pooled"]
        assert rec["n"] == 1
        assert (
            rec["benchmark_version"]
            is rec["physics_version"]
            is rec["prompt_version"]
            is None
        )
        assert rec["benchmark_versions"] == []
        assert not rec["eligible"]
    pooled = client.get("/api/leaderboard?pooled=true").json()
    assert len(pooled) == 2
    assert all(
        r["pooled"] and r["blindfolded"] == "mixed" and not r["eligible"]
        for r in pooled
    )


def test_weapons_api_matches_bundled_reference_and_exposes_build(monkeypatch):
    import server
    from fastapi.testclient import TestClient

    monkeypatch.setenv("STICKBLADE_BUILD_SHA", "fixture-revision")
    reference = json.loads(Path("research/balance_report.json").read_text())[
        "published_balance"
    ]
    client = TestClient(server.app)
    for r in client.get("/api/weapons").json():
        assert r["balance"] == reference[r["id"]]
        assert r["balance"]["status"] == "withdrawn"
        assert r["balance"]["side_a_win_rate"] is None
        assert r["spec_fingerprint"] == B.SPEC_FINGERPRINT
        assert r["build_sha"] == "fixture-revision"
    assert client.get("/api/version").json()["build_sha"] == "fixture-revision"


def test_unset_budget_is_null_not_zero(monkeypatch):
    from costs import budgets, budget_state

    for value in ("", "0", "-1", "nan", "inf", "garbage"):
        monkeypatch.setenv("BUDGET_DAILY_USD", value)
        assert budgets()["daily_usd"] is None
        assert budget_state(1, 1)["daily"]["status"] == "unset"


def test_storage_analytics_protocol_and_signatures(tmp_path):
    import inspect
    from storage_contract import StorageContract
    from storage_supabase import SupabaseStorage

    local = LocalStorage(str(tmp_path))
    remote = SupabaseStorage.__new__(SupabaseStorage)  # structure only, no HTTP claims
    for store in (local, remote):
        assert isinstance(store, StorageContract)
        inspect.signature(store.quality_rows).bind(
            metrics_only=True, limit=None, public_only=True
        )
        inspect.signature(store.leaderboard).bind(pooled=True)
        inspect.signature(store.metrics_snapshot).bind()


def test_missing_metrics_are_explicitly_unsupported_not_healthy(monkeypatch):
    import server
    from fastapi.testclient import TestClient

    monkeypatch.setattr(server, "store", object())
    payload = TestClient(server.app).get("/api/metrics").json()
    assert payload["storage"] == {"available": False, "support": "unsupported"}


def test_export_limit_discloses_truncation_for_every_format(tmp_path, monkeypatch):
    import server
    from fastapi.testclient import TestClient

    store = LocalStorage(str(tmp_path))
    monkeypatch.setattr(server, "store", store)
    for _ in range(2):
        mid = store.create_match("bot:pro", "bot:distance", ["tip"], blind=False)
        with store._conn() as c:
            c.execute("UPDATE matches SET status='done' WHERE id=?", (mid,))
    client = TestClient(server.app)
    data = client.get("/api/export?limit=1").json()
    assert data["count"] == 1 and data["truncated"] is True
    assert client.get("/api/export?limit=2").json()["truncated"] is False
    for fmt in ("csv", "jsonl"):
        response = client.get("/api/export", params={"limit": 1, "fmt": fmt})
        assert response.headers["x-export-truncated"] == "true"


def test_quality_failure_does_not_become_an_empty_dataset(monkeypatch):
    import server
    class Broken:
        def quality_rows(self, *args, **kwargs):
            raise RuntimeError('test database failure')
    monkeypatch.setattr(server, 'store', Broken())
    models, summary = server._quality_cell(None, None, None, None, None)
    assert not models
    assert summary['evidence_level'] == 'unavailable'
    assert summary['available'] is False


def test_fallback_quality_counts_are_effective_and_policy_independent():
    r = row(fallback_used=True, ranking_eligible=True, fallback_policy='operational')
    c = DQ.classify_match(r)
    assert c['silent_fallback'] and c['stored_ranking_eligible']
    assert not c['ranking_eligible']
    assert DQ.summary([r])['ranking_eligible_matches'] == 0
    assert DQ.rollup_models([r])['model/a']['ranking_eligible_matches'] == 0
