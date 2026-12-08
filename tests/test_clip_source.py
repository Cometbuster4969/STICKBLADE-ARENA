"""Integration tests for tools/clip_source.py against a REAL storage backend.

These use `stickblade/storage.py:LocalStorage` — the same class the server
runs — in a temp directory: create matches, finish them with replays, cast a
vote, then assert the clip pipeline sees exactly what the database says.
The Supabase backend shares the `export_matches` / `get_replay` / `voted`
contract, so the adapter is exercised for real here without network access.
"""
from __future__ import annotations

import json
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import clip_pick  # noqa: E402
import clip_source  # noqa: E402
from _clipfix import make_replay  # noqa: E402


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """A real LocalStorage with three finished matches and one vote."""
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    from storage import LocalStorage
    st = LocalStorage(root=str(tmp_path / "arena"))

    ids = {}
    # 1. blind + voted  (the only kind that may be clipped from a blind match)
    ids["blind_voted"] = st.create_match("mock:duelist", "bot:pro", ["tip"],
                                         blind=True, weapon="sword", seed=11)
    # 2. blind + not voted  (must be excluded / refused)
    ids["blind_open"] = st.create_match("mock:duelist", "bot:pro", ["tip"],
                                        blind=True, weapon="flail", seed=12)
    # 3. non-blind  (identity is already public: usable without a vote)
    ids["named"] = st.create_match("mock:berserker", "mock:duelist", ["tip"],
                                   blind=False, weapon="bow", seed=13)
    # 4. never finished
    ids["queued"] = st.create_match("mock:duelist", "bot:pro", ["tip"],
                                    blind=True, weapon="spear", seed=14)

    st.finish_match(ids["blind_voted"], "a", "kill", 12,
                    make_replay(n_frames=40, blind=True, winner_low_hp=8.0))
    st.finish_match(ids["blind_open"], "b", "points", 9,
                    make_replay(n_frames=40, blind=True, weapon="flail",
                                winner=1, lethal=False))
    st.finish_match(ids["named"], "a", "kill", 6,
                    make_replay(n_frames=40, weapon="bow", arrows=1,
                                winner_low_hp=9.4))

    st.record_vote(ids["blind_voted"], "a")
    return st, ids


# ------------------------------------------------------------- selection
def test_only_finished_matches_are_listed(store):
    st, ids = store
    rows = clip_source.select(st, only_voted=False)
    listed = {r["id"] for r in rows}
    assert ids["queued"] not in listed
    assert ids["blind_voted"] in listed and ids["named"] in listed


def test_voted_comes_from_the_database_not_a_file(store):
    st, ids = store
    rows = clip_source.select(st, only_voted=True)
    assert {r["id"] for r in rows} == {ids["blind_voted"]}
    assert clip_source.voted_ids(rows) == {ids["blind_voted"]}


def test_filters_by_weapon_and_min_turns(store):
    st, ids = store
    assert [r["id"] for r in clip_source.select(st, only_voted=False,
                                                weapon="bow")] == [ids["named"]]
    rows = clip_source.select(st, only_voted=False, min_turns=10)
    assert {r["id"] for r in rows} == {ids["blind_voted"]}      # 12 turns
    assert clip_source.select(st, only_voted=False, min_turns=99) == []


def test_days_window_excludes_old_matches(store):
    st, ids = store
    with st._conn() as c:                       # age one row by 30 days
        c.execute("UPDATE matches SET created=? WHERE id=?",
                  (time.time() - 30 * 86400, ids["named"]))
    recent = {r["id"] for r in clip_source.select(st, only_voted=False, days=1)}
    assert ids["named"] not in recent
    assert ids["blind_voted"] in recent


# --------------------------------------------------------- materialising
def test_replays_are_written_under_their_match_id(store, tmp_path):
    st, ids = store
    rows = clip_source.select(st, only_voted=False)
    paths, missing = clip_source.materialise(st, rows, str(tmp_path / "corpus"))
    assert missing == []
    names = {os.path.basename(p) for p in paths}
    assert f"{ids['blind_voted']}.json" in names
    for p in paths:
        data = json.load(open(p))
        assert "frames" in data and "meta" in data
        # the stem is what clip_pick uses as the match id
        assert clip_pick.match_id_of(p) == os.path.basename(p)[:-5]


def test_missing_replay_blob_is_reported_not_fatal(store, tmp_path):
    st, ids = store
    os.remove(os.path.join(st.replay_dir, ids["named"] + ".json"))
    rows = clip_source.select(st, only_voted=False)
    paths, missing = clip_source.materialise(st, rows, str(tmp_path / "c"))
    assert missing == [ids["named"]]
    assert len(paths) == 2


# -------------------------------------------------------------- naming
def test_names_are_only_derived_for_voted_matches(store, tmp_path):
    st, ids = store
    res = clip_source.corpus(store=st, out_dir=str(tmp_path / "c"),
                             only_voted=False)
    names = res["names"]
    assert ids["blind_voted"] in names          # voted -> may be named
    assert ids["blind_open"] not in names       # unvoted -> must stay hidden
    assert ids["queued"] not in names


def test_flip_maps_canvas_sides_to_models(store):
    st, ids = store
    rows = clip_source.select(st, only_voted=False)
    mid = ids["blind_voted"]
    st.set_flip(mid, False)
    plain = clip_source.canvas_names(st.export_matches())[mid]
    assert plain == {0: "mock:duelist", 1: "bot:pro"}

    st.set_flip(mid, True)                      # model_a rendered as Fighter B
    flipped = clip_source.canvas_names(st.export_matches())[mid]
    assert flipped == {0: "bot:pro", 1: "mock:duelist"}


def test_voted_match_gets_its_model_names_in_the_headline(store, tmp_path):
    st, ids = store
    res = clip_source.corpus(store=st, out_dir=str(tmp_path / "c"))
    picked, refused = clip_pick.rank(res["paths"], voted=res["voted"],
                                     names_by_id=res["names"])
    revealed = [d for d in picked if d["match_id"] == ids["blind_voted"]]
    assert revealed, refused
    text = revealed[0]["headline"] + " " + clip_pick.caption(
        revealed[0]["replay"], names=revealed[0]["names"])
    assert "DUELIST" in text or "PRO" in text
    assert "GREEN FIGHTER" not in text


def test_unvoted_blind_match_never_leaks_a_name(store, tmp_path):
    st, ids = store
    res = clip_source.corpus(store=st, out_dir=str(tmp_path / "c"),
                             only_voted=False)
    picked, refused = clip_pick.rank(res["paths"], voted=res["voted"],
                                     names_by_id=res["names"])
    for d in picked:
        if d["match_id"] == ids["blind_open"]:       # must not happen
            raise AssertionError("unvoted blind match was ranked")
    assert any("blind" in r for r in refused)


# --------------------------------------------------------- end to end
def test_corpus_then_rank_respects_the_vote_rule(store, tmp_path):
    st, ids = store
    res = clip_source.corpus(store=st, out_dir=str(tmp_path / "corpus"),
                             only_voted=False)
    assert res["stats"]["matches"] == 3
    assert res["stats"]["voted"] == 1

    picked, refused = clip_pick.rank(res["paths"], voted=res["voted"])
    picked_ids = {d["match_id"] for d in picked}
    # the voted blind match and the non-blind one survive
    assert ids["blind_voted"] in picked_ids
    assert ids["named"] in picked_ids
    # the unvoted blind match is refused, with the reason spelled out
    assert ids["blind_open"] not in picked_ids
    assert any("blind" in r for r in refused)


def test_corpus_has_no_votes_manifest_shortcut(store, tmp_path):
    """With only_voted, everything returned is clip-ready by construction."""
    st, ids = store
    res = clip_source.corpus(store=st, out_dir=str(tmp_path / "c"),
                             only_voted=True)
    assert res["voted"] == {ids["blind_voted"]}
    picked, refused = clip_pick.rank(res["paths"], voted=res["voted"])
    assert refused == []


# ------------------------------------------------------------------ cli
def test_clip_make_dry_run_against_the_database(store, tmp_path, capsys):
    import clip_make
    st, ids = store
    rc = clip_make.main(["--db", "--backend", "local", "--data-dir", st.root,
                         "--corpus-dir", str(tmp_path / "corpus"),
                         "--top", "2", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "[db]" in out
    assert "clip-worthy replay" in out
    assert ids["blind_voted"] in out


def test_clip_make_db_with_no_eligible_matches_exits_cleanly(tmp_path, capsys):
    import clip_make
    from storage import LocalStorage
    empty = LocalStorage(root=str(tmp_path / "empty"))
    rc = clip_make.main(["--db", "--backend", "local", "--data-dir", empty.root,
                         "--corpus-dir", str(tmp_path / "c"), "--dry-run"])
    assert rc == 2
    assert "no finishable replays" in capsys.readouterr().err


# ----------------------------------------------------------------- store
def test_open_store_prefers_supabase_only_when_configured(monkeypatch, tmp_path):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    st, name = clip_source.open_store(root=str(tmp_path / "local"))
    assert name == "local"
    assert os.path.isdir(st.replay_dir)

    # With credentials present, `auto` must NOT silently fall back to SQLite.
    # (Constructing it touches no network — no probe happens until a query.)
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "test-key")
    monkeypatch.chdir(tmp_path)          # SupabaseStorage makes ./arena_data
    st2, name2 = clip_source.open_store()
    assert name2 == "supabase"
    assert st2.url == "https://example.supabase.co"

    # ...and asking for Supabase with no credentials is an error, not a fallback
    monkeypatch.delenv("SUPABASE_URL")
    with pytest.raises(RuntimeError):
        clip_source.open_store(backend="supabase")
