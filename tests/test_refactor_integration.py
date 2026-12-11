"""Keep the main-branch module split compatible with benchmark hardening."""
import pytest


@pytest.mark.parametrize("name", [
    "store", "jobs", "tournament_jobs", "OBS", "OBS_LOCK", "LIVE_STATE",
    "LIVE_STATE_LOCK", "MATCH_MODES", "MATCH_FLIP", "MATCH_API_KEYS",
    "_live_init", "_live_snapshot", "_obs_bump",
])
def test_http_layer_reexports_single_runtime_state(name):
    import runtime
    import server
    assert getattr(server, name) is getattr(runtime, name)


@pytest.mark.parametrize("name", [
    "store", "jobs", "tournament_jobs", "MATCH_MODES", "MATCH_FLIP",
    "MATCH_API_KEYS", "_live_init", "_obs_bump",
])
def test_workers_share_runtime_objects(name):
    import runtime
    import workers
    assert getattr(workers, name) is getattr(runtime, name)


def test_prompt_extraction_preserves_public_interface():
    import brains
    import prompts
    for name in ("PROMPT_VERSION", "SYSTEM_PROMPT", "build_state", "bow_footwork"):
        assert getattr(brains, name) is getattr(prompts, name)


def test_extracted_worker_persists_current_spec_replay(tmp_path, monkeypatch):
    import conftest
    conftest.init_pygame()
    import benchmark
    import workers
    from storage import LocalStorage

    store = LocalStorage(root=str(tmp_path))
    monkeypatch.setattr(workers, "store", store)
    # Isolate all per-match configuration from the background API worker.
    for name in ("MATCH_MODES", "MATCH_FLIP", "MATCH_API_KEYS"):
        monkeypatch.setattr(workers, name, {})
    mid = store.create_match("mock:berserker", "mock:duelist", ["tip"],
                             seed=42, match_length="sprint")
    workers.MATCH_FLIP[mid] = True
    workers.run_simulation(mid)
    row = store.get_match(mid)
    assert row["status"] == "done", row.get("error")
    assert row["spec_fingerprint"] == benchmark.SPEC_FINGERPRINT
    assert row["fallback_policy"] == "strict"
    assert row["flip"]
    assert mid not in workers.MATCH_MODES
    assert mid not in workers.MATCH_API_KEYS
    assert mid not in workers.MATCH_FLIP
