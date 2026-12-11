"""Real PostgreSQL transaction tests (not a REST mock).

Set STICKBLADE_TEST_POSTGRES to a DISPOSABLE database named stickblade_test.
CI supplies a PostgreSQL service. No production credentials or provider calls.
"""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import threading
import time

import pytest

DSN = os.environ.get("STICKBLADE_TEST_POSTGRES")
pytestmark = pytest.mark.skipif(
    not DSN, reason="requires disposable PostgreSQL; enabled in CI"
)


@pytest.fixture
def pg():
    psycopg = pytest.importorskip("psycopg")
    from psycopg.conninfo import conninfo_to_dict

    assert conninfo_to_dict(DSN).get("dbname") == "stickblade_test", (
        "refusing destructive tests on non-test DB"
    )
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute(Path("stickblade/supabase_schema.sql").read_text())
        c.execute(
            "TRUNCATE votes,elo,tournament_matches,tournaments,matches RESTART IDENTITY CASCADE"
        )
        yield c


def match(
    pg,
    mid="race",
    a="alpha/model",
    b="beta/model",
    fp="test-spec",
    flip=False,
    eligible=True,
):
    pg.execute(
        """INSERT INTO matches(id,created,model_a,model_b,sharp,weapon,mode,arena,
       blindfolded,status,blind,voted,flip,spec_fingerprint,ranking_eligible)
       VALUES (%s,%s,%s,%s,'tip','sword','macro','normal',false,'done',true,false,%s,%s,%s)""",
        (mid, time.time(), a, b, flip, fp, eligible),
    )
    return mid


def vote(mid, choice="a", tier="expert"):
    import psycopg

    with psycopg.connect(DSN) as c:
        return c.execute(
            "SELECT record_match_vote(%s,%s,'a','b','a',4,%s)", (mid, choice, tier)
        ).fetchone()[0]


def test_postgres_duplicate_vote_race_is_exactly_once(pg):
    mid = match(pg)
    barrier = threading.Barrier(32)

    def cast(_):
        barrier.wait()
        return vote(mid)

    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(cast, range(32)))
    assert sum(not r.get("already_voted", False) for r in results) == 1
    assert pg.execute("SELECT COUNT(*) FROM votes").fetchone()[0] == 1
    assert pg.execute(
        "SELECT sum(wins),sum(losses),sum(draws) FROM elo"
    ).fetchone() == (1, 1, 0)
    assert pg.execute(
        "SELECT entertainment,confidence,voter_tier FROM votes"
    ).fetchone() == ("b", 4, "expert")
    assert pg.execute("SELECT voted FROM matches").fetchone()[0]


def test_postgres_reversed_pairs_serialize_without_lost_updates(pg):
    ids = [
        match(
            pg,
            str(i),
            a="alpha/model" if i % 2 else "beta/model",
            b="beta/model" if i % 2 else "alpha/model",
        )
        for i in range(40)
    ]
    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(vote, ids))
    assert all(r["accepted"] and not r.get("already_voted") for r in results)
    assert pg.execute("SELECT COUNT(*) FROM votes").fetchone()[0] == 40
    assert pg.execute(
        "SELECT sum(wins),sum(losses),sum(draws) FROM elo"
    ).fetchone() == (40, 40, 0)
    assert pg.execute("SELECT sum(rating) FROM elo").fetchone()[0] == pytest.approx(
        2000
    )


def test_postgres_rolls_back_vote_elo_and_flag_on_failure(pg):
    mid = match(pg)
    pg.execute("""CREATE OR REPLACE FUNCTION inject_vote_failure() RETURNS trigger LANGUAGE plpgsql AS $$
       BEGIN RAISE EXCEPTION 'injected rollback'; END$$;
       CREATE TRIGGER fail_vote BEFORE UPDATE ON elo FOR EACH ROW EXECUTE FUNCTION inject_vote_failure();""")
    try:
        with pytest.raises(Exception, match="injected rollback"):
            vote(mid)
        assert pg.execute("SELECT COUNT(*) FROM votes").fetchone()[0] == 0
        assert pg.execute("SELECT COUNT(*) FROM elo").fetchone()[0] == 0
        assert not pg.execute("SELECT voted FROM matches").fetchone()[0]
    finally:
        pg.execute("DROP TRIGGER fail_vote ON elo; DROP FUNCTION inject_vote_failure()")
    assert vote(mid)["elo_change"]["alpha/model"] == 16


def test_postgres_versions_selfplay_flip_and_exclusions(pg):
    vote(match(pg, "old", fp="old-spec"), "b")
    vote(match(pg, "new", fp="new-spec", flip=True), "a")
    vote(match(pg, "mirror", a="same", b="same"))
    result = vote(match(pg, "excluded", eligible=False))
    assert result["ranking_excluded"] and result["elo_change"] == {}
    assert (
        pg.execute(
            "SELECT rating FROM elo WHERE model='beta/model' AND spec_fingerprint='new-spec'"
        ).fetchone()[0]
        == 1016
    )
    assert pg.execute(
        "SELECT wins,losses,draws,rating FROM elo WHERE model='same'"
    ).fetchone() == (0, 0, 1, 1000)
    assert pg.execute("SELECT COUNT(*) FROM elo").fetchone()[0] == 5


def test_postgres_invalid_vote_and_unknown_match_do_not_write(pg):
    mid = match(pg)
    with pytest.raises(Exception, match="invalid vote"):
        vote(mid, "invalid")
    assert vote("not-found")["accepted"] is False
    assert pg.execute("SELECT COUNT(*) FROM votes").fetchone()[0] == 0


def test_postgres_migration_keeps_legacy_ratings_unattributed(pg):
    pg.execute(
        "ALTER TABLE elo DROP CONSTRAINT elo_pkey; ALTER TABLE elo DROP COLUMN spec_fingerprint;"
        "ALTER TABLE elo ADD PRIMARY KEY(model,sharp,weapon,mode,arena,blindfolded)"
    )
    pg.execute(
        "INSERT INTO elo(model,sharp,weapon,mode,arena,blindfolded,rating) VALUES ('legacy','tip','sword','macro','normal',false,1370)"
    )
    schema = Path("stickblade/supabase_schema.sql").read_text()
    pg.execute(schema)
    pg.execute(schema)
    assert pg.execute(
        "SELECT rating,spec_fingerprint FROM elo WHERE model='legacy'"
    ).fetchone() == (1370, "legacy-unversioned")
    # A role with PUBLIC privileges cannot call the mutating RPC directly.
    assert (
        pg.execute(
            "SELECT COUNT(*) FROM pg_proc p,aclexplode(p.proacl) a WHERE p.proname='record_match_vote' AND a.grantee=0 AND a.privilege_type='EXECUTE'"
        ).fetchone()[0]
        == 0
    )


def test_postgres_metrics_parity_with_sqlite(pg, tmp_path):
    from storage import LocalStorage

    st = LocalStorage(str(tmp_path))
    now = time.time()
    for i, status in enumerate(("done", "error", "error", "queued")):
        pg.execute(
            "INSERT INTO matches(id,created,status,latency_ms_a,latency_ms_b) VALUES (%s,%s,%s,%s,%s)",
            (str(i), now, status, 10 * (i + 1), 20 * (i + 1)),
        )
        with st._conn() as c:
            c.execute(
                "INSERT INTO matches(id,created,status,latency_ms_a,latency_ms_b) VALUES (?,?,?,?,?)",
                (str(i), now, status, 10 * (i + 1), 20 * (i + 1)),
            )
    snapshot = pg.execute("SELECT arena_metrics_snapshot()").fetchone()[0]
    assert snapshot == st.metrics_snapshot()
    assert snapshot["rates"]["failure_24h"] == pytest.approx(2 / 3, abs=0.0001)


def test_supabase_storage_record_vote_uses_atomic_rpc(pg, monkeypatch):
    # Execute the adapter's chosen RPC against actual PostgreSQL. This is
    # Python/SQL contract coverage; it is NOT a deployed PostgREST HTTP test.
    from storage_supabase import SupabaseStorage

    st = object.__new__(SupabaseStorage)
    mid = match(pg)
    calls = []

    def rest(method, table, params=None, body=None, prefer=None):
        calls.append((method, table, body))
        assert method == "POST" and table == "rpc/record_match_vote"
        return pg.execute(
            "SELECT record_match_vote(%s,%s,%s,%s,%s,%s,%s)",
            tuple(
                body[k]
                for k in (
                    "p_match_id",
                    "p_choice",
                    "p_execution",
                    "p_entertainment",
                    "p_deserved",
                    "p_confidence",
                    "p_voter_tier",
                )
            ),
        ).fetchone()[0]

    monkeypatch.setattr(st, "_rest", rest)
    monkeypatch.setattr(
        st, "reveal", lambda _: {"models": ["alpha/model", "beta/model"]}
    )
    assert (
        st.record_vote(mid, "a", {"entertainment": "b"}, 4, "expert")["elo_change"][
            "alpha/model"
        ]
        == 16
    )
    assert st.record_vote(mid, "a")["already_voted"]
    assert len(calls) == 2

    def missing(*args, **kwargs):
        raise RuntimeError("RPC not installed")

    monkeypatch.setattr(st, "_rest", missing)
    with pytest.raises(RuntimeError, match="RPC not installed"):
        st.record_vote(mid, "a")


def test_fallback_eligible_flag_cannot_bypass_rpc_ranking_guard(pg):
    mid = match(pg)
    pg.execute("UPDATE matches SET fallback_used=true,ranking_eligible=true,fallback_policy='operational' WHERE id=%s", (mid,))
    result = vote(mid)
    assert result["ranking_excluded"] is True
    assert pg.execute("SELECT count(*) FROM votes").fetchone()[0] == 1
    assert pg.execute("SELECT count(*) FROM elo").fetchone()[0] == 0
