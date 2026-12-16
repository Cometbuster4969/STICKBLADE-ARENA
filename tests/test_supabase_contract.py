"""HTTP-level adapter contracts using httpx.MockTransport, not live Supabase."""

import json
import time

import httpx
import pytest
import benchmark as B
from storage_supabase import SupabaseStorage


@pytest.fixture
def adapter():
    st = SupabaseStorage(url="https://database.invalid", key="test-only")
    st.http.close()
    state = {
        "matches": [],
        "votes": [],
        "elo": [],
        "tournaments": [],
        "tournament_matches": [],
        "replays": {},
    }
    seen = []

    def transport(req):
        seen.append(req)
        if "/storage/v1/object/" in req.url.path:
            key = req.url.path.split("/")[-1]
            if req.method == "POST":
                state["replays"][key] = json.loads(req.content)
                return httpx.Response(200, json={})
            return (
                httpx.Response(200, json=state["replays"][key])
                if key in state["replays"]
                else httpx.Response(404)
            )
        table = req.url.path.split("/")[-1]
        if table == "arena_metrics_snapshot":
            return httpx.Response(
                200, json={"matches": {"total": len(state["matches"])}}
            )
        params = dict(req.url.params)
        rows = state[table]

        def matches(r):
            for k, v in params.items():
                if v.startswith("eq.") and k not in ("select", "order"):
                    wanted = v[3:]
                    actual = r.get(k)
                    if isinstance(actual, bool):
                        actual = str(actual).lower()
                    if str(actual) != wanted:
                        return False
                elif v.startswith("in.") and str(r.get(k)) not in v[4:-1].split(","):
                    return False
            if (
                params.get("or") == "(blind.eq.false,voted.eq.true)"
                and r.get("blind", True)
                and not r.get("voted")
            ):
                return False
            if (
                params.get("or") == "(cancelled.eq.false,cancelled.is.null)"
                and r.get("cancelled") is True
            ):
                return False
            return True

        selected = [r for r in rows if matches(r)]
        if req.method == "POST":
            row = json.loads(req.content)
            rows.append(row)
            return httpx.Response(201, json=[row])
        if req.method == "PATCH":
            body = json.loads(req.content)
            for r in selected:
                r.update(body)
            return httpx.Response(200, json=selected)
        # Respect Prefer: count=exact and projections so mocks cannot conceal
        # missing Content-Range headers or missing selected columns.
        resp_headers = {}
        if req.headers.get("prefer") == "count=exact":
            total = len(selected)
            resp_headers["Content-Range"] = f"0-0/{total}" if total else "*/0"
        cols = params.get("select")
        selected = [
            {k: r.get(k) for k in cols.split(",")} if cols else dict(r)
            for r in selected
        ]
        return httpx.Response(
            200,
            headers=resp_headers,
            json=selected[int(params.get("offset", "0")): int(params.get("offset", "0")) + int(params.get("limit", "50000"))],
        )

    st.http = httpx.Client(transport=httpx.MockTransport(transport))
    yield st, state, seen
    st.http.close()


def test_match_lifecycle_keeps_all_provenance_and_vote_fields(adapter):
    st, state, seen = adapter
    mid = st.create_match(
        "a/model",
        "b/model",
        ["tip"],
        seed=7,
        mode="joint",
        arena="ice",
        match_length="sprint",
    )
    assert st.get_match(mid)["spec_fingerprint"] == B.SPEC_FINGERPRINT
    st.set_flip(mid, True)
    st.set_status(mid, "running")
    prov = B.provenance(
        "a/model",
        "b/model",
        seed=7,
        models_used_a={"a/model": 1},
        prompt_tokens_a=150,
        completion_tokens_a=20,
        api_calls_a=2,
        usage_complete_a=False,
    )
    replay = {
        "meta": {"metrics": {"damage_dealt_a": 20, "damage_dealt_b": 10}},
        "frames": [],
    }
    st.finish_match(mid, "a", "kill", 4, replay, commentary="done", provenance=prov)
    assert st.get_replay(mid) == replay
    assert st.get_replay("missing") is None
    row = st.get_match(mid)
    assert (
        row["prompt_tokens_a"] == 150
        and row["api_calls_a"] == 2
        and row["usage_complete_a"] is False
    )
    assert row["status"] == "done" and row["flip"]
    assert st.get_match("missing") is None
    assert st.export_matches(public_only=True) == []
    state["matches"][0]["voted"] = True
    state["matches"][0]["prompt_version"] = "stored-old-version"
    state["votes"].append(
        {
            "id": "v",
            "match_id": mid,
            "created": time.time(),
            "choice": "a",
            "execution": "b",
            "entertainment": "b",
            "deserved": "a",
            "confidence": 4,
            "voter_tier": "expert",
        }
    )
    row = st.export_matches()[0]
    assert row["prompt_version"] == "stored-old-version"
    assert (
        row["votes"][0]["voter_tier"] == "expert" and row["votes"][0]["confidence"] == 4
    )
    assert st.recent_matches()[0]["id"] == mid
    assert st.metrics_snapshot()["matches"]["total"] == 1
    assert st.vote_rate_stats()["lifetime"]["voted"] == 1
    assert st.quality_rows()[0]["usage_complete_a"] is False
    assert len(st.preference_pairs(tier="expert")) == 1
    assert st.preference_pairs(tier="casual") == []
    assert len(st.preference_pairs(spec_fingerprint="other-version")) == 0
    # Finished matches are immutable and cannot be cancelled.
    assert st.cancel_match(mid) is False
    assert st.get_match(mid)["status"] == "done"
    # Queued/running matches can be cancelled, and finish_match will not
    # overwrite a cancelled match back to 'done'.
    mid_q = st.create_match("a/model", "b/model", ["tip"], seed=8)
    assert st.cancel_match(mid_q) is True and st.is_cancelled(mid_q) is True
    assert st.finish_match(mid_q, "a", "kill", 2, replay) is False
    assert st.get_match(mid_q)["status"] == "error"
    st.cleanup_stale_matches()
    assert st.get_match(mid)["status"] == "done"
    assert st.get_match(mid_q)["status"] == "error"
    # The final done write comes AFTER complete provenance, not before.
    patches = [json.loads(r.content) for r in seen if r.method == "PATCH"]
    assert next(i for i, p in enumerate(patches) if "model_used_a" in p) < next(
        i for i, p in enumerate(patches) if p.get("status") == "done"
    )


def test_missing_schema_never_retries_without_versions(adapter):
    st, state, seen = adapter

    def fail(req):
        return httpx.Response(400, json={"message": "column missing"})

    st.http.close()
    st.http = httpx.Client(transport=httpx.MockTransport(fail))
    with pytest.raises(httpx.HTTPStatusError):
        st.create_match("a", "b", ["tip"])
    with pytest.raises(httpx.HTTPStatusError):
        st.set_provenance("id", {"ranking_eligible": False})
    with pytest.raises(httpx.HTTPStatusError):
        st.quality_rows()


def test_tournament_contract(adapter):
    st, state, seen = adapter
    tid = st.create_tournament(
        "test", ["a", "b", "c", "d"], "sword", ["tip"], "ice", "macro"
    )
    st.set_tournament_status(tid, "running")
    st.set_tournament_round(tid, 1)
    st.add_tournament_match(tid, 1, 0, "a", "b")
    st.bind_tournament_match(tid, 1, 0, "match")
    st.set_tournament_match_winner(tid, 1, 0, "a")
    st.finish_tournament(tid, "a")
    t = st.get_tournament(tid)
    assert t["models"] == ["a", "b", "c", "d"] and t["winner_model"] == "a"
    assert (
        t["matches"][0]["match_id"] == "match"
        and t["matches"][0]["winner_model"] == "a"
    )
    assert st.recent_tournaments()[0]["status"] == "done"
    assert st.get_tournament("missing") is None


def test_leaderboard_filters_one_version_and_aggregates_cells(adapter):
    st, state, seen = adapter
    for arena, rating in (("normal", 1100), ("ice", 1200)):
        state["elo"].append(
            {
                "model": "a",
                "sharp": "tip",
                "weapon": "sword",
                "mode": "macro",
                "arena": arena,
                "blindfolded": False,
                "spec_fingerprint": B.SPEC_FINGERPRINT,
                "rating": rating,
                "wins": 1,
                "losses": 0,
                "draws": 0,
            }
        )
    state["elo"].append({**state["elo"][0], "rating": 1500, "spec_fingerprint": "old"})
    assert len(st.leaderboard()) == 2
    assert st.leaderboard(pooled=True)[0]["rating"] == 1150
    assert st.leaderboard(pooled=True)[0]["blindfolded"] == "mixed"
    assert st.leaderboard(arena="ice")[0]["rating"] == 1200
    assert st.leaderboard(spec_fingerprint="old")[0]["rating"] == 1500
    st.leaderboard(sharp="tip", weapon="sword", mode="macro", blindfolded=False)
    assert seen[-1].url.params["spec_fingerprint"] == "eq." + B.SPEC_FINGERPRINT


def test_server_capped_short_pages_are_followed_to_exhaustion():
    st = SupabaseStorage.__new__(SupabaseStorage)
    records = [{"id": str(i)} for i in range(1201)]
    calls = []

    def rest(method, table, params=None, **kwargs):
        calls.append(params)
        start = int(params["offset"])
        # A server max_rows lower than the requested 500 must not truncate.
        return records[start:start + min(137, int(params["limit"]))]

    st._rest = rest
    assert st._paged("matches") == records
    assert calls[-1]["offset"] == "1201"
    assert len(calls) > 8
    assert st._paged("matches", limit=600) == records[:600]


def test_repeated_page_fails_closed_instead_of_fabricating_completion():
    st = SupabaseStorage.__new__(SupabaseStorage)
    st._rest = lambda *args, **kwargs: [{"id": "same-page"}]
    with pytest.raises(RuntimeError, match="repeated analytics page"):
        st._paged("matches")


def test_vote_queries_chunk_url_and_preserve_all_pages():
    st = SupabaseStorage.__new__(SupabaseStorage)
    seen = []

    def page(table, params):
        seen.append(params)
        mids = params["match_id"][4:-1].split(",")
        assert len(mids) <= 100
        return [{"match_id": mid} for mid in mids]

    st._paged = page
    mids = [f"{i:012x}" for i in range(1234)]
    assert len(st._votes_for_matches(mids)) == 1234
    assert len(seen) == 13
