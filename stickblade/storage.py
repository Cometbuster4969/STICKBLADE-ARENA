"""Storage layer for the web arena.

Local backend: SQLite (matches, votes, Elo) + files (replay JSON).
The interface is intentionally tiny so a SupabaseStorage drop-in replacement
only has to implement these same methods (Postgres tables + Storage bucket).
"""
import json
import os
import sqlite3
import threading
import time
import uuid

from billing import BillingError, InsufficientCredits

K_FACTOR = 32
START_ELO = 1000.0


class _ClosingConnection(sqlite3.Connection):
    """sqlite3.Connection that commits/rolls back AND closes on __exit__."""

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()


class LocalStorage:
    def __init__(self, root="arena_data"):
        self.root = root
        self.replay_dir = os.path.join(root, "replays")
        os.makedirs(self.replay_dir, exist_ok=True)
        self.db_path = os.path.join(root, "arena.db")
        self._lock = threading.Lock()
        self._init_db()

    def _conn(self):
        c = sqlite3.connect(self.db_path, timeout=30.0, factory=_ClosingConnection)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=5000")
        return c

    def _init_db(self):
        with self._conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript("""
            CREATE TABLE IF NOT EXISTS matches (
                id TEXT PRIMARY KEY,
                created REAL,
                model_a TEXT, model_b TEXT,
                sharp TEXT,
                weapon TEXT DEFAULT 'sword',
                -- Mode (macro | joint) and arena (normal | ice | low_gravity)
                -- are part of the eval axis — different control regime or
                -- physics = different rating cell. Persisted per-match so
                -- votes update the RIGHT elo row instead of silently
                -- clobbering the (macro, normal) default. Both default to
                -- their "vanilla" values so any pre-existing INSERTs that
                -- don't set them behave exactly as before the migration.
                mode TEXT DEFAULT 'macro',
                arena TEXT DEFAULT 'normal',
                -- Tier S #3: blindfolded variant. When true, build_state()
                -- strips derived spatial booleans (facing_enemy, higher/
                -- lower/level) and forces the model to reason from raw
                -- coords. Separate rating cell = separate eval axis.
                blindfolded INTEGER DEFAULT 0,
                status TEXT,            -- queued | running | done | error
                winner_side TEXT,       -- a | b | draw | NULL  (canvas-side: a=green, b=blue)
                method TEXT,
                turns INTEGER,
                error TEXT,
                blind INTEGER DEFAULT 1,
                voted INTEGER DEFAULT 0,
                flip INTEGER DEFAULT 0, -- 1 = model_a was rendered as Fighter B (blue)
                commentary TEXT,        -- post-fight 2-sentence commentary/roast
                -- Tier S #3: automated proxy metrics computed from the
                -- replay event stream at finish_match() time. Powers the
                -- objective-skill leaderboard alongside human-vote Elo.
                -- All NULL if the replay didn't include a metrics dict
                -- (older code, malformed replay). See recorder._proxy_metrics.
                damage_dealt_a   REAL,
                damage_dealt_b   REAL,
                hits_landed_a    INTEGER,
                hits_landed_b    INTEGER,
                hits_attempted_a INTEGER,
                hits_attempted_b INTEGER,
                fallback_turns_a INTEGER,
                fallback_turns_b INTEGER,
                avg_distance     REAL,
                -- ---- benchmark spec v1.0: per-match provenance ----
                -- Every published match is pinned to a version triple so
                -- cross-date leaderboard slices stay interpretable.
                benchmark_version TEXT,
                physics_version   TEXT,
                prompt_version    TEXT,
                spec_fingerprint  TEXT,
                seed              INTEGER,   -- NULL = unseeded (not reproducible)
                match_length      TEXT,      -- sprint | standard | full
                max_turns         INTEGER,
                fallback_policy   TEXT,      -- strict | operational | demo
                model_used_a      TEXT,      -- after buddy/fallback swaps
                model_used_b      TEXT,
                provider_used_a   TEXT,
                provider_used_b   TEXT,
                fallback_used     INTEGER DEFAULT 0,
                latency_ms_a      REAL,
                latency_ms_b      REAL,
                invalid_actions_a INTEGER DEFAULT 0,
                invalid_actions_b INTEGER DEFAULT 0,
                ranking_eligible  INTEGER DEFAULT 1,
                cancelled         INTEGER DEFAULT 0,
                -- Per-fighter damage attempt/landing split is in the replay;
                -- these denormalised copies power the public dashboard
                -- without re-reading multi-MB replay blobs.
                models_used_a     TEXT,      -- JSON {model_id: turns}
                models_used_b     TEXT,
                paid_calls_a      INTEGER DEFAULT 0,
                paid_calls_b      INTEGER DEFAULT 0,
                billing_usage_recorded INTEGER NOT NULL DEFAULT 0,
                -- Non-secret routing metadata: a BYOK-only paid match has no
                -- match_charges row, but must not silently use the server key
                -- after a restart when the user's key is no longer in memory.
                byok_requested    INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS votes (
                id TEXT PRIMARY KEY,
                match_id TEXT, created REAL,
                choice TEXT,             -- a | b | draw  (tactical; ranked)
                -- Separate vote axes (action-plan §6). Only `choice` feeds
                -- the ranking; the rest exist so we can measure the gap
                -- between "fought intelligently" and "was fun to watch".
                execution TEXT,          -- a | b | draw | NULL
                entertainment TEXT,
                deserved TEXT,
                confidence INTEGER       -- 1..5 self-reported, NULL = skipped
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_votes_match_id ON votes(match_id);
            -- Elo is segmented per (model, sharp, weapon, mode, arena,
            -- blindfolded). PK evolution documented in AGENTS.md §10.5
            -- ELO CELL KEY changelog. Pre-migration rows land at the
            -- (macro, normal, 0) defaults which is what every historical
            -- match was actually run under.
            CREATE TABLE IF NOT EXISTS elo (
                model TEXT,
                sharp TEXT,
                weapon TEXT DEFAULT 'sword',
                mode TEXT DEFAULT 'macro',
                arena TEXT DEFAULT 'normal',
                blindfolded INTEGER DEFAULT 0,
                rating REAL,
                wins INTEGER DEFAULT 0, losses INTEGER DEFAULT 0,
                draws INTEGER DEFAULT 0,
                PRIMARY KEY (model, sharp, weapon, mode, arena, blindfolded)
            );
            CREATE TABLE IF NOT EXISTS tournaments (
                id            TEXT PRIMARY KEY,
                created       REAL,
                name          TEXT,
                size          INTEGER,            -- 4 | 8
                weapon        TEXT DEFAULT 'sword',
                sharp         TEXT,               -- comma-joined zones
                arena         TEXT DEFAULT 'normal',
                mode          TEXT DEFAULT 'macro',
                status        TEXT,               -- queued | running | done | error
                current_round INTEGER DEFAULT 0,
                winner_model  TEXT,
                models        TEXT,               -- JSON array of model ids in seed order
                error         TEXT
            );
            CREATE TABLE IF NOT EXISTS tournament_matches (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                tournament_id TEXT,
                round         INTEGER,
                slot          INTEGER,            -- position within the round (0..n-1)
                match_id      TEXT,               -- FK -> matches.id (NULL while pending)
                model_a       TEXT,
                model_b       TEXT,
                winner_model  TEXT,               -- model id of winner (NULL while pending)
                UNIQUE (tournament_id, round, slot)
            );

            -- Private billing state.  These tables are never exposed by the
            -- public match/export APIs.  Credits are integer units; money is
            -- stored only on payment rows in minor currency units.
            CREATE TABLE IF NOT EXISTS profiles (
                id                   TEXT PRIMARY KEY,
                email                TEXT,
                google_email_verified INTEGER NOT NULL DEFAULT 0,
                credits              INTEGER NOT NULL DEFAULT 0 CHECK(credits >= 0),
                created_at           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS credit_ledger (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id         TEXT NOT NULL,
                amount          INTEGER NOT NULL,
                kind            TEXT NOT NULL,
                match_id        TEXT,
                payment_id      TEXT,
                operation_key   TEXT NOT NULL UNIQUE,
                created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS match_charges (
                match_id        TEXT PRIMARY KEY,
                user_id         TEXT NOT NULL,
                model_a         TEXT NOT NULL,
                model_b         TEXT NOT NULL,
                cost_a          INTEGER NOT NULL DEFAULT 0,
                cost_b          INTEGER NOT NULL DEFAULT 0,
                reserved_cost   INTEGER NOT NULL CHECK(reserved_cost >= 0),
                charged_cost    INTEGER NOT NULL DEFAULT 0,
                status          TEXT NOT NULL DEFAULT 'reserved',
                request_hash    TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                tournament_id   TEXT,
                allowed_paid_models TEXT NOT NULL DEFAULT '[]',
                byok            INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, idempotency_key)
            );
            CREATE TABLE IF NOT EXISTS tournament_billing (
                tournament_id   TEXT PRIMARY KEY,
                user_id         TEXT NOT NULL,
                email           TEXT,
                email_verified  INTEGER NOT NULL DEFAULT 0,
                quote           TEXT NOT NULL,
                request_hash    TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                status          TEXT NOT NULL DEFAULT 'reserved',
                created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, idempotency_key)
            );
            CREATE TABLE IF NOT EXISTS payments (
                id                  TEXT PRIMARY KEY,
                checkout_session_id TEXT NOT NULL UNIQUE,
                user_id             TEXT NOT NULL,
                pack_id             TEXT NOT NULL,
                amount_minor        INTEGER NOT NULL,
                currency            TEXT NOT NULL,
                credits             INTEGER NOT NULL,
                status              TEXT NOT NULL,
                created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """)
            # ------ idempotent migrations (so existing DBs pick up new cols)
            for ddl in [
                # Tier S #1 → #2 legacy
                "ALTER TABLE matches ADD COLUMN weapon TEXT DEFAULT 'sword'",
                "ALTER TABLE matches ADD COLUMN flip   INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN commentary TEXT",
                "ALTER TABLE matches ADD COLUMN mode   TEXT DEFAULT 'macro'",
                "ALTER TABLE matches ADD COLUMN arena  TEXT DEFAULT 'normal'",
                "ALTER TABLE elo     ADD COLUMN weapon TEXT DEFAULT 'sword'",
                "ALTER TABLE elo     ADD COLUMN mode   TEXT DEFAULT 'macro'",
                "ALTER TABLE elo     ADD COLUMN arena  TEXT DEFAULT 'normal'",
                # Tier S #3: blindfolded variant + proxy metric columns
                "ALTER TABLE matches ADD COLUMN blindfolded      INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN damage_dealt_a   REAL",
                "ALTER TABLE matches ADD COLUMN damage_dealt_b   REAL",
                "ALTER TABLE matches ADD COLUMN hits_landed_a    INTEGER",
                "ALTER TABLE matches ADD COLUMN hits_landed_b    INTEGER",
                "ALTER TABLE matches ADD COLUMN hits_attempted_a INTEGER",
                "ALTER TABLE matches ADD COLUMN hits_attempted_b INTEGER",
                "ALTER TABLE matches ADD COLUMN fallback_turns_a INTEGER",
                "ALTER TABLE matches ADD COLUMN fallback_turns_b INTEGER",
                "ALTER TABLE matches ADD COLUMN avg_distance     REAL",
                "ALTER TABLE elo     ADD COLUMN blindfolded      INTEGER DEFAULT 0",
                # ---- benchmark spec v1.0 provenance ----
                "ALTER TABLE matches ADD COLUMN benchmark_version TEXT",
                "ALTER TABLE matches ADD COLUMN physics_version   TEXT",
                "ALTER TABLE matches ADD COLUMN prompt_version    TEXT",
                "ALTER TABLE matches ADD COLUMN spec_fingerprint  TEXT",
                "ALTER TABLE matches ADD COLUMN seed              INTEGER",
                "ALTER TABLE matches ADD COLUMN match_length      TEXT",
                "ALTER TABLE matches ADD COLUMN max_turns         INTEGER",
                "ALTER TABLE matches ADD COLUMN fallback_policy   TEXT",
                "ALTER TABLE matches ADD COLUMN model_used_a      TEXT",
                "ALTER TABLE matches ADD COLUMN model_used_b      TEXT",
                "ALTER TABLE matches ADD COLUMN provider_used_a   TEXT",
                "ALTER TABLE matches ADD COLUMN provider_used_b   TEXT",
                "ALTER TABLE matches ADD COLUMN fallback_used     INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN latency_ms_a      REAL",
                "ALTER TABLE matches ADD COLUMN latency_ms_b      REAL",
                "ALTER TABLE matches ADD COLUMN invalid_actions_a INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN invalid_actions_b INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN ranking_eligible  INTEGER DEFAULT 1",
                "ALTER TABLE matches ADD COLUMN cancelled         INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN models_used_a     TEXT",
                "ALTER TABLE matches ADD COLUMN models_used_b     TEXT",
                # ---- multi-axis votes ----
                "ALTER TABLE votes ADD COLUMN execution      TEXT",
                "ALTER TABLE votes ADD COLUMN entertainment  TEXT",
                "ALTER TABLE votes ADD COLUMN deserved       TEXT",
                "ALTER TABLE votes ADD COLUMN confidence     INTEGER",
                # ---- §6 expert-evaluator track ----
                "ALTER TABLE votes ADD COLUMN voter_tier     TEXT DEFAULT 'casual'",
                # ---- paid tournament/private billing metadata ----
                "ALTER TABLE match_charges ADD COLUMN tournament_id TEXT",
                "ALTER TABLE match_charges ADD COLUMN allowed_paid_models TEXT NOT NULL DEFAULT '[]'",
                "ALTER TABLE match_charges ADD COLUMN byok INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE tournament_billing ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0",
                # ---- §33 cost accounting (provider-reported tokens) ----
                "ALTER TABLE matches ADD COLUMN prompt_tokens_a     INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN completion_tokens_a INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN prompt_tokens_b     INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN completion_tokens_b INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN api_calls_a         INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN api_calls_b         INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN paid_calls_a        INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN paid_calls_b        INTEGER DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN billing_usage_recorded INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE matches ADD COLUMN byok_requested INTEGER NOT NULL DEFAULT 0",
            ]:
                try:
                    c.execute(ddl)
                except sqlite3.OperationalError:
                    pass  # column already there
            # ------ PK promotion on `elo`
            # PK evolution (see AGENTS.md §10.5 ELO CELL KEY changelog):
            #   original: (model, sharp)
            #   Tier S #1: (model, sharp, weapon)                   [pre-CI era]
            #   Tier S #2: (model, sharp, weapon, mode, arena)      [prior commit]
            #   Tier S #3: (model, sharp, weapon, mode, arena, blindfolded)  [this]
            # SQLite can't ALTER a PK. If the existing PK isn't the full
            # 6-tuple, rebuild the table (create-copy-swap) inside a txn.
            try:
                cols = c.execute("PRAGMA table_info(elo)").fetchall()
                pk_cols = {row["name"] for row in cols if row["pk"]}
                needs_promotion = ("mode" not in pk_cols or "arena" not in pk_cols
                                   or "blindfolded" not in pk_cols)
            except sqlite3.OperationalError:
                needs_promotion = False
            if needs_promotion:
                # Backfill NULLs on any pre-existing rows so the composite
                # PK is well-defined (explicit UPDATE runs once at
                # migration time — no per-vote COALESCE cost).
                c.execute("UPDATE elo SET mode        = COALESCE(mode,        'macro')")
                c.execute("UPDATE elo SET arena       = COALESCE(arena,       'normal')")
                c.execute("UPDATE elo SET weapon      = COALESCE(weapon,      'sword')")
                c.execute("UPDATE elo SET blindfolded = COALESCE(blindfolded, 0)")
                # Recreate table with the full 6-key PK, copy data, swap in.
                # NOTE: individual c.execute() calls (NOT executescript)
                # because executescript() issues an implicit COMMIT that
                # conflicts with sqlite3's connection-level implicit txn
                # under `with self._conn() as c:`. Learned in Tier S #2.
                c.execute("""
                    CREATE TABLE elo_new (
                        model TEXT,
                        sharp TEXT,
                        weapon TEXT DEFAULT 'sword',
                        mode TEXT DEFAULT 'macro',
                        arena TEXT DEFAULT 'normal',
                        blindfolded INTEGER DEFAULT 0,
                        rating REAL,
                        wins INTEGER DEFAULT 0, losses INTEGER DEFAULT 0,
                        draws INTEGER DEFAULT 0,
                        PRIMARY KEY (model, sharp, weapon, mode, arena, blindfolded)
                    )
                """)
                c.execute("""
                    INSERT INTO elo_new
                        (model, sharp, weapon, mode, arena, blindfolded,
                         rating, wins, losses, draws)
                    SELECT
                        model, sharp, weapon,
                        COALESCE(mode,        'macro'),
                        COALESCE(arena,       'normal'),
                        COALESCE(blindfolded, 0),
                        rating, wins, losses, draws
                    FROM elo
                """)
                c.execute("DROP TABLE elo")
                c.execute("ALTER TABLE elo_new RENAME TO elo")
                # Explicit commit: defense-in-depth against Python
                # sqlite3's txn tracker getting confused after mixed DDL.
                c.commit()

        # Preserve the legacy aggregate as explicitly unversioned. Never
        # attribute existing mixed ratings to the current prompt/engine.
        with self._conn() as c:
            for side in ("a", "b"):
                if "usage_complete_"+side not in {r[1] for r in c.execute("PRAGMA table_info(matches)")}:
                    c.execute("ALTER TABLE matches ADD COLUMN usage_complete_"+side+" INTEGER DEFAULT 1")
            columns = {r[1] for r in c.execute("PRAGMA table_info(elo)")}
            if "spec_fingerprint" not in columns:
                c.execute("ALTER TABLE elo RENAME TO elo_legacy_migration")
                c.execute("""CREATE TABLE elo (
                    model TEXT, sharp TEXT, weapon TEXT, mode TEXT, arena TEXT,
                    blindfolded INTEGER, spec_fingerprint TEXT NOT NULL,
                    rating REAL DEFAULT 1000, wins INTEGER DEFAULT 0,
                    losses INTEGER DEFAULT 0, draws INTEGER DEFAULT 0,
                    PRIMARY KEY(model,sharp,weapon,mode,arena,blindfolded,spec_fingerprint))""")
                c.execute("""INSERT INTO elo SELECT model,sharp,weapon,mode,arena,
                    blindfolded,'legacy-unversioned',rating,wins,losses,draws
                    FROM elo_legacy_migration""")
                c.execute("DROP TABLE elo_legacy_migration")

    # ----------------------------------------------------------- matches
    def create_match(self, model_a, model_b, sharp, blind=True, weapon="sword",
                     mode="macro", arena="normal", blindfolded=False,
                     seed=None, match_length="full", max_turns=None,
                     fallback_policy="strict", match_id=None, billing=None,
                     return_info=False, byok_requested=False):
        """Insert a match, optionally reserving credits atomically.

        Existing callers keep the original string return value.  The HTTP
        paid-match path uses ``return_info=True`` to distinguish a new match
        from an idempotent retry and to avoid queueing the same match twice.
        """
        from benchmark import (max_turns_for, FALLBACK_POLICIES,
                               DEFAULT_FALLBACK_POLICY, MATCH_LENGTHS,
                               DEFAULT_MATCH_LENGTH, BENCHMARK_VERSION,
                               PHYSICS_VERSION, SPEC_FINGERPRINT)
        from brains import PROMPT_VERSION
        mid = match_id or uuid.uuid4().hex[:12]
        if billing is not None:
            # The match row, not a caller-supplied billing copy, is the source
            # of truth for the two charged model IDs.
            billing = {**billing, "model_a": model_a, "model_b": model_b}
        ml = (match_length or DEFAULT_MATCH_LENGTH).lower()
        if ml not in MATCH_LENGTHS:
            ml = DEFAULT_MATCH_LENGTH
        pol = fallback_policy if fallback_policy in FALLBACK_POLICIES \
            else DEFAULT_FALLBACK_POLICY
        eligible = 0 if pol == "demo" else 1
        with self._lock, self._conn() as c:
            if billing is not None:
                # Serialize balance check + deduction across independent
                # storage instances/processes, not just this object's lock.
                c.execute("BEGIN IMMEDIATE")
                existing = self._existing_match_charge(c, billing)
                if existing is not None:
                    if return_info:
                        return {"match_id": existing["match_id"],
                                "created": False, "charge": dict(existing)}
                    return existing["match_id"]
            c.execute(
                "INSERT INTO matches (id, created, model_a, model_b, sharp,"
                " weapon, mode, arena, blindfolded, status, blind,"
                " benchmark_version, physics_version, prompt_version,"
                " spec_fingerprint, seed, match_length, max_turns,"
                " fallback_policy, ranking_eligible, byok_requested)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, time.time(), model_a, model_b, ",".join(sharp),
                 weapon, mode, arena, int(bool(blindfolded)),
                 "queued", int(blind),
                 BENCHMARK_VERSION, PHYSICS_VERSION, str(PROMPT_VERSION),
                 SPEC_FINGERPRINT, seed, ml,
                 int(max_turns) if max_turns else max_turns_for(ml),
                 pol, eligible, int(bool(byok_requested))))
            if billing is not None:
                # Insert the parent row first so this also works when SQLite
                # foreign-key enforcement is enabled.  The charge, balance
                # deduction and ledger entry remain in the same transaction.
                self._reserve_match_credits(c, mid, billing)
        if return_info:
            return {"match_id": mid, "created": True}
        return mid

    @staticmethod
    def _ensure_profile_conn(c, user_id: str, email: str | None = None,
                             verified: bool = False):
        c.execute(
            "INSERT INTO profiles(id,email,google_email_verified) VALUES(?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "email=COALESCE(excluded.email,profiles.email), "
            "google_email_verified=MAX(profiles.google_email_verified,"
            "excluded.google_email_verified), "
            "updated_at=CURRENT_TIMESTAMP",
            (user_id, email, int(bool(verified))))

    def ensure_profile(self, user_id: str, email: str | None = None,
                       verified: bool = False) -> dict:
        with self._lock, self._conn() as c:
            self._ensure_profile_conn(c, user_id, email, verified)
            row = c.execute("SELECT * FROM profiles WHERE id=?", (user_id,)).fetchone()
            return dict(row)

    def get_credit_balance(self, user_id: str) -> int:
        with self._conn() as c:
            row = c.execute("SELECT credits FROM profiles WHERE id=?",
                            (user_id,)).fetchone()
            return int(row["credits"]) if row else 0

    @staticmethod
    def _existing_match_charge(c, billing: dict):
        row = c.execute(
            "SELECT * FROM match_charges WHERE user_id=? AND idempotency_key=?",
            (billing["user_id"], billing["idempotency_key"])).fetchone()
        if row is not None and row["request_hash"] != billing["request_hash"]:
            raise BillingError("idempotency key was used for a different match",
                               409, "idempotency_conflict")
        return row

    def _reserve_match_credits(self, c, mid: str, billing: dict):
        values = [billing.get("cost_a", 0), billing.get("cost_b", 0),
                  billing.get("reserved_cost")]
        if any(isinstance(v, bool) or not isinstance(v, int) for v in values):
            raise BillingError("invalid paid-match credit quote", 400,
                               "invalid_credit_quote")
        cost_a, cost_b, reserved = values
        if (cost_a < 0 or cost_b < 0 or reserved <= 0
                or reserved != cost_a + cost_b
                or not billing.get("user_id") or not billing.get("idempotency_key")
                or not billing.get("request_hash")):
            raise BillingError("invalid paid-match credit quote", 400,
                               "invalid_credit_quote")
        if not billing.get("email_verified"):
            raise BillingError("paid match requires a verified Google identity",
                               401, "authentication_required")
        self._ensure_profile_conn(c, billing["user_id"], billing.get("email"),
                                  True)
        row = c.execute("SELECT credits FROM profiles WHERE id=?",
                        (billing["user_id"],)).fetchone()
        if row is None or int(row["credits"]) < reserved:
            raise InsufficientCredits()
        c.execute("UPDATE profiles SET credits=credits-?, updated_at=CURRENT_TIMESTAMP "
                  "WHERE id=?", (reserved, billing["user_id"]))
        c.execute(
            "INSERT INTO credit_ledger(user_id,amount,kind,match_id,operation_key) "
            "VALUES(?,?,?,?,?)",
            (billing["user_id"], -reserved, "reserve", mid, f"reserve:{mid}"))
        c.execute(
            "INSERT INTO match_charges(match_id,user_id,model_a,model_b,cost_a,cost_b,"
            "reserved_cost,charged_cost,status,request_hash,idempotency_key,"
            "tournament_id,allowed_paid_models,byok) "
            "VALUES(?,?,?,?,?,?,?,0, 'reserved',?,?,?,?,?)",
            (mid, billing["user_id"], billing["model_a"], billing["model_b"],
             cost_a, cost_b, reserved, billing["request_hash"],
             billing["idempotency_key"], billing.get("tournament_id"),
             json.dumps(list(billing.get("allowed_paid_models") or [])),
             int(bool(billing.get("byok")))))

    def get_match_charge(self, mid: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM match_charges WHERE match_id=?",
                            (mid,)).fetchone()
            return dict(row) if row else None

    @staticmethod
    def _settle_match_charge_conn(c, mid: str, charged_cost: int) -> dict:
        """Settlement on an already-locked transaction connection."""
        row = c.execute("SELECT * FROM match_charges WHERE match_id=?",
                        (mid,)).fetchone()
        if row is None:
            return {"match_id": mid, "charged_cost": 0, "no_charge": True}
        charge = dict(row)
        if charge["status"] in ("settled", "partial", "refunded"):
            profile = c.execute("SELECT credits FROM profiles WHERE id=?",
                                (charge["user_id"],)).fetchone()
            balance = int(profile["credits"]) if profile else 0
            return {"match_id": mid, "charged_cost": charge["charged_cost"],
                    "refunded_cost": charge["reserved_cost"] - charge["charged_cost"],
                    "status": charge["status"], "duplicate": True,
                    "balance": balance}
        reserved = int(charge["reserved_cost"])
        charged = max(0, min(int(charged_cost), reserved))
        refund = reserved - charged
        if refund:
            c.execute("UPDATE profiles SET credits=credits+?, updated_at=CURRENT_TIMESTAMP "
                      "WHERE id=?", (refund, charge["user_id"]))
            c.execute(
                "INSERT INTO credit_ledger(user_id,amount,kind,match_id,operation_key) "
                "VALUES(?,?,?,?,?)",
                (charge["user_id"], refund, "refund", mid, f"refund:{mid}"))
        status = "settled" if charged == reserved else ("refunded" if charged == 0 else "partial")
        c.execute(
            "UPDATE match_charges SET charged_cost=?, status=?, updated_at=CURRENT_TIMESTAMP "
            "WHERE match_id=?", (charged, status, mid))
        profile = c.execute("SELECT credits FROM profiles WHERE id=?",
                            (charge["user_id"],)).fetchone()
        balance = int(profile["credits"]) if profile else 0
        return {"match_id": mid, "charged_cost": charged,
                "refunded_cost": refund, "status": status,
                "balance": balance}

    def settle_match_charge(self, mid: str, charged_cost: int) -> dict:
        """Idempotently settle a reservation and refund any unused amount."""
        with self._lock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            return self._settle_match_charge_conn(c, mid, charged_cost)

    def record_credit_purchase(self, user_id: str, event_id: str,
                               checkout_session_id: str, pack_id: str,
                               amount_minor: int, currency: str,
                               credits: int) -> dict:
        """Grant purchased credits exactly once, including concurrent retries."""
        if not user_id or not event_id or not checkout_session_id \
                or int(credits) <= 0 or int(amount_minor) <= 0:
            raise BillingError("invalid credit purchase", 400,
                               "invalid_credit_purchase")
        with self._lock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            rows = c.execute(
                "SELECT * FROM payments WHERE id=? OR checkout_session_id=? "
                "ORDER BY id LIMIT 2", (event_id, checkout_session_id)).fetchall()
            if len(rows) > 1:
                raise BillingError("conflicting payment event", 409,
                                   "payment_conflict")
            existing = rows[0] if rows else None
            if existing is not None:
                # Stripe may emit checkout.session.completed and then
                # checkout.session.async_payment_succeeded with different
                # event IDs for the same Checkout session.  They are one
                # purchase, not a conflict or a second grant.  A reused event
                # ID with a different session, or changed amount/pack/user,
                # is still a conflict.
                same_checkout = existing["checkout_session_id"] == checkout_session_id
                if not same_checkout:
                    raise BillingError("conflicting payment event", 409,
                                       "payment_conflict")
                # Compare the financial payload even when the event ID changed.
                if not (existing["user_id"] == user_id
                        and existing["pack_id"] == pack_id
                        and int(existing["amount_minor"]) == int(amount_minor)
                        and existing["currency"].lower() == currency.lower()
                        and int(existing["credits"]) == int(credits)):
                    raise BillingError("conflicting payment event", 409,
                                       "payment_conflict")
                # A repeated session/event is a duplicate, never a second
                # grant.  Read the balance on this same transaction connection.
                profile = c.execute("SELECT credits FROM profiles WHERE id=?",
                                    (user_id,)).fetchone()
                balance = int(profile["credits"]) if profile else 0
                return {"credits_granted": 0, "duplicate": True,
                        "balance": balance}
            self._ensure_profile_conn(c, user_id)
            c.execute("UPDATE profiles SET credits=credits+?, updated_at=CURRENT_TIMESTAMP "
                      "WHERE id=?", (credits, user_id))
            c.execute(
                "INSERT INTO payments(id,checkout_session_id,user_id,pack_id,amount_minor,"
                "currency,credits,status) VALUES(?,?,?,?,?,?,?, 'paid')",
                (event_id, checkout_session_id, user_id, pack_id, amount_minor,
                 currency, credits))
            c.execute(
                "INSERT INTO credit_ledger(user_id,amount,kind,payment_id,operation_key) "
                "VALUES(?,?,?,?,?)",
                (user_id, credits, "purchase", event_id, f"purchase:{event_id}"))
            balance = c.execute("SELECT credits FROM profiles WHERE id=?",
                                (user_id,)).fetchone()["credits"]
            return {"credits_granted": int(credits), "duplicate": False,
                    "balance": int(balance)}

    def cancel_match(self, mid):
        """User-initiated cancel (action-plan §13).

        Marks the row cancelled + errored; the worker checks the flag and
        stops. Only queued/running matches can be cancelled — a finished
        match is immutable (its result is published data).
        """
        with self._lock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT status FROM matches WHERE id=?", (mid,)).fetchone()
            if row is None or row["status"] not in ("queued", "running"):
                return False
            c.execute(
                "UPDATE matches SET cancelled=1, status='error',"
                " error='cancelled by user' WHERE id=?", (mid,))
            if row["status"] == "queued":
                # No worker can make a provider call after this queued row is
                # cancelled; return the whole hold in the same transaction.
                charge = c.execute("SELECT match_id FROM match_charges"
                                   " WHERE match_id=? AND status='reserved'",
                                   (mid,)).fetchone()
                if charge:
                    self._settle_match_charge_conn(c, mid, 0)
            return True

    def is_cancelled(self, mid):
        with self._conn() as c:
            r = c.execute("SELECT cancelled FROM matches WHERE id=?",
                          (mid,)).fetchone()
        return bool(r and r["cancelled"])

    def set_provenance(self, mid, prov: dict):
        """Persist the outcome-side provenance (model actually used,
        provider, latency, fallback, invalid actions, eligibility)."""
        if not prov:
            return
        def _j(v):
            try:
                return json.dumps(v) if v else None
            except (TypeError, ValueError):
                return None
        with self._lock, self._conn() as c:
            c.execute(
                "UPDATE matches SET model_used_a=?, model_used_b=?,"
                " provider_used_a=?, provider_used_b=?,"
                " fallback_used=?, latency_ms_a=?, latency_ms_b=?,"
                " invalid_actions_a=?, invalid_actions_b=?,"
                " ranking_eligible=?, models_used_a=?, models_used_b=?,"
                " prompt_tokens_a=?, completion_tokens_a=?,"
                " prompt_tokens_b=?, completion_tokens_b=?,"
                " api_calls_a=?, api_calls_b=?, usage_complete_a=?, usage_complete_b=?,"
                " paid_calls_a=?, paid_calls_b=?, billing_usage_recorded=1"
                " WHERE id=?",
                (prov.get("model_used_a"), prov.get("model_used_b"),
                 prov.get("provider_used_a"), prov.get("provider_used_b"),
                 int(bool(prov.get("fallback_used"))),
                 prov.get("latency_ms_a"), prov.get("latency_ms_b"),
                 int(prov.get("invalid_actions_a") or 0),
                 int(prov.get("invalid_actions_b") or 0),
                 int(bool(prov.get("ranking_eligible", True)) and not prov.get("fallback_used")),
                 _j(prov.get("models_used_a")), _j(prov.get("models_used_b")),
                 # §33: what the providers actually billed. Zero (not NULL)
                 # when a provider does not report usage, so a cost rollup
                 # cannot accidentally treat "unreported" as "free".
                 int(prov.get("prompt_tokens_a") or 0),
                 int(prov.get("completion_tokens_a") or 0),
                 int(prov.get("prompt_tokens_b") or 0),
                 int(prov.get("completion_tokens_b") or 0),
                 int(prov.get("api_calls_a") or 0),
                 int(prov.get("api_calls_b") or 0),
                 int(bool(prov.get("usage_complete_a",True))),
                 int(bool(prov.get("usage_complete_b",True))),
                 int(prov.get("paid_calls_a") or 0),
                 int(prov.get("paid_calls_b") or 0),
                 mid))

    def metrics_snapshot(self):
        """Observability rollup (action-plan §19).

        Cheap aggregate queries over the matches table — no replay blobs
        touched, so this is safe to poll every few seconds from a status
        page. Returns counts by status, completion/error/fallback/vote
        rates, and latency percentiles over the last 24h + lifetime.
        """
        import time as _time
        since = _time.time() - 86400
        with self._conn() as c:
            def _cnt(where="", params=()):
                return c.execute(
                    "SELECT COUNT(*) FROM matches WHERE 1=1 " + where,
                    tuple(params)).fetchone()[0]
            total = _cnt()
            done = _cnt("AND status='done'")
            err = _cnt("AND status='error'")
            running = _cnt("AND status IN ('queued','running')")
            voted = _cnt("AND voted=1")
            fb = _cnt("AND fallback_used=1")
            ineligible = _cnt("AND ranking_eligible=0")
            day_done = _cnt("AND status='done' AND created>=?", (since,))
            day_err = _cnt("AND status='error' AND created>=?", (since,))
            lats = [r[0] for r in c.execute(
                "SELECT latency_ms_a FROM matches WHERE latency_ms_a"
                " IS NOT NULL AND created>=?", (since,)).fetchall()]
            lats += [r[0] for r in c.execute(
                "SELECT latency_ms_b FROM matches WHERE latency_ms_b"
                " IS NOT NULL AND created>=?", (since,)).fetchall()]
            votes = c.execute("SELECT COUNT(*) FROM votes").fetchone()[0]
        lats = sorted(x for x in lats if x is not None)

        def _pct(p):
            if not lats:
                return None
            return round(lats[min(len(lats) - 1, int(p * len(lats)))], 1)
        return {
            "matches": {"total": total, "done": done, "error": err,
                        "queued_or_running": running, "voted": voted,
                        "fallback_used": fb, "ranking_ineligible": ineligible,
                        "votes": votes},
            "rates": {
                "completion": round(done / total, 4) if total else 0.0,
                "error": round(err / total, 4) if total else 0.0,
                "failure_24h": round(day_err / (day_done + day_err), 4)
                               if (day_done + day_err) else 0.0,
                "fallback": round(fb / done, 4) if done else 0.0,
                "vote_through": round(voted / done, 4) if done else 0.0,
            },
            "latency_ms_24h": {"n": len(lats), "p50": _pct(0.50),
                               "p90": _pct(0.90), "p95": _pct(0.95),
                               "max": round(lats[-1], 1) if lats else None},
            "matches_24h": {"done": day_done, "error": day_err},
        }

    def set_flip(self, mid, flip: bool):
        """Persist the random A↔green/B↔blue mapping for this match."""
        with self._lock, self._conn() as c:
            c.execute("UPDATE matches SET flip=? WHERE id=?",
                      (1 if flip else 0, mid))

    def set_status(self, mid, status, error=None):
        with self._lock, self._conn() as c:
            c.execute("UPDATE matches SET status=?, error=? WHERE id=?",
                      (status, error, mid))

    def cleanup_stale_matches(self, error_msg="Server restarted while match was in progress"):
        """Fail stale rows/tournaments and settle every reserved hold safely.

        A queued row had no worker/provider call and is refunded.  A running
        or error row with recorded usage is settled from that usage; without
        a usage marker it conservatively consumes the reservation.  In
        particular, an errored tournament fight is never refunded merely
        because its final status is ``error`` — it may already have spent
        provider calls before the process died.
        """
        with self._lock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")

            def charged_for(charge, row):
                if row["status"] == "queued":
                    return 0
                if not row["billing_usage_recorded"]:
                    return int(charge["reserved_cost"])
                charged = 0
                for slot in ("a", "b"):
                    prov_side = slot
                    if row["flip"]:
                        prov_side = "b" if slot == "a" else "a"
                    if int(row[f"paid_calls_{prov_side}"] or 0) > 0:
                        charged += int(charge[f"cost_{slot}"] or 0)
                return charged

            rows = c.execute(
                "SELECT * FROM matches WHERE status IN ('queued','running') "
                "OR id IN (SELECT match_id FROM match_charges WHERE status='reserved')"
            ).fetchall()
            # A bracket can be interrupted before its first fight gets a
            # charge row. Include those tournaments too, not just tournaments
            # discoverable through match_charges.
            tournament_ids = {
                row["id"] for row in c.execute(
                    "SELECT id FROM tournaments WHERE status IN ('queued','running')"
                ).fetchall()
            }
            for row in rows:
                mid = row["id"]
                stale = row["status"] in ("queued", "running")
                if stale:
                    c.execute(
                        "UPDATE matches SET status='error', error=? WHERE id=?",
                        (error_msg, mid))
                charge = c.execute(
                    "SELECT * FROM match_charges WHERE match_id=? AND status='reserved'",
                    (mid,)).fetchone()
                if charge is not None:
                    self._settle_match_charge_conn(
                        c, mid, charged_for(charge, row))
            for tid in tournament_ids:
                # The interrupted bracket cannot continue in this process.
                c.execute("UPDATE tournaments SET status='error', error=? WHERE id=?",
                          (error_msg, tid))
                # Usually the loop above has already settled every hold. Keep
                # a defensive pass for rows inserted by an interrupted writer;
                # error rows use recorded usage or fail closed, never blanket
                # refunds.
                pending = c.execute(
                    "SELECT mc.match_id FROM match_charges mc "
                    "JOIN matches m ON m.id=mc.match_id "
                    "WHERE mc.tournament_id=? AND mc.status='reserved' "
                    "AND m.status IN ('queued','error')", (tid,)).fetchall()
                for match_row in pending:
                    match = c.execute(
                        "SELECT * FROM matches WHERE id=?",
                        (match_row["match_id"],)).fetchone()
                    charge = c.execute(
                        "SELECT * FROM match_charges WHERE match_id=?",
                        (match_row["match_id"],)).fetchone()
                    if match is not None and charge is not None:
                        self._settle_match_charge_conn(
                            c, match_row["match_id"], charged_for(charge, match))
                c.execute("UPDATE tournament_billing SET status='aborted',"
                          " updated_at=CURRENT_TIMESTAMP WHERE tournament_id=?", (tid,))

    def finish_match(self, mid, winner_side, method, turns, replay,
                     commentary=None, provenance=None):
        path = os.path.join(self.replay_dir, mid + ".json")
        import tempfile
        with tempfile.NamedTemporaryFile(mode="w", dir=self.replay_dir,
                                         suffix=".tmp", delete=False) as f:
            tmp = f.name
            try:
                json.dump(replay, f, separators=(",", ":"))
            except BaseException:
                os.unlink(tmp)
                raise
        os.replace(tmp, path)
        # Eligibility MUST be durable before status=done permits a vote.
        if provenance:
            self.set_provenance(mid, provenance)
        # Tier S #3: extract proxy metrics from replay.meta.metrics
        # and persist as top-level columns on `matches`. Kept optional
        # (COALESCE-safe) so a replay build that didn't include metrics
        # (older code paths, malformed replays) doesn't crash the finish.
        m = (replay.get("meta") or {}).get("metrics") or {}
        with self._lock, self._conn() as c:
            cur = c.execute(
                "UPDATE matches SET status='done', winner_side=?, method=?,"
                " turns=?, commentary=?,"
                " damage_dealt_a=?, damage_dealt_b=?,"
                " hits_landed_a=?, hits_landed_b=?,"
                " hits_attempted_a=?, hits_attempted_b=?,"
                " fallback_turns_a=?, fallback_turns_b=?,"
                " avg_distance=?"
                " WHERE id=? AND COALESCE(cancelled, 0)=0",
                (winner_side, method, turns, commentary,
                 m.get("damage_dealt_a"),   m.get("damage_dealt_b"),
                 m.get("hits_landed_a"),    m.get("hits_landed_b"),
                 m.get("hits_attempted_a"), m.get("hits_attempted_b"),
                 m.get("fallback_turns_a"), m.get("fallback_turns_b"),
                 m.get("avg_distance"),
                 mid))
            return cur.rowcount > 0
    def get_match(self, mid):
        with self._conn() as c:
            r = c.execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
        return dict(r) if r else None

    def get_replay(self, mid):
        path = os.path.join(self.replay_dir, mid + ".json")
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return json.load(f)

    def recent_matches(self, limit=20):
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM matches WHERE status='done'"
                " ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def export_matches(self, since=None, until=None, limit=10000,
                       include_votes=True, public_only=False):
        """Tier-A #3: bulk export of completed matches for the dataset
        dump. Powers /api/export and the eventual daily HF Datasets
        snapshot (huggingface.co/datasets/Pioneer37/stickblade-matches).

        Returns a list of match dicts, each augmented with:
          * `prompt_version` — pinned per-match from PROMPT_VERSION at
            finish time, so cross-version leaderboard slices stay honest
          * `votes` — list of votes on this match (if include_votes)

        Filters:
          * `since` / `until` — unix epoch bounds on matches.created;
            None means unbounded on that side
          * `limit` — hard cap to keep the query bounded even under
            HN-frontpage load. 10k is well above any realistic daily
            volume; if we ever hit it we paginate

        No PII in matches (model IDs, sharp zones, weapon, arena, mode,
        blindfolded, timings, proxy metrics, winner, commentary). Votes
        are anonymous (id + match_id + created + choice — no IP, no
        user id, we don't track those).

        Deliberately DOES NOT include replay JSON blobs — those live in
        the replays/ storage bucket and are per-match multi-MB. Exposing
        them via this endpoint would balloon the response and OOM the
        HF Space. Consumers who want a specific replay call the existing
        /api/replay/{mid} endpoint per-id after seeing the match in the
        export.
        """
        where = ["status='done'"]
        if public_only:
            where.append("(blind=0 OR voted=1)")
        params = []
        if since is not None:
            where.append("created >= ?"); params.append(float(since))
        if until is not None:
            where.append("created <= ?"); params.append(float(until))
        params.append(int(limit))
        with self._conn() as c:
            # Same B608 comment as elsewhere — 'where' is hardcoded
            # strings, user values through params tuple. Bandit-skipped
            # globally in .bandit for this reason.
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM matches WHERE " + " AND ".join(where) +
                " ORDER BY created ASC LIMIT ?", params).fetchall()]
            if include_votes and rows:
                mids = tuple(r["id"] for r in rows)
                # sqlite3 IN () with a tuple needs len() placeholders
                placeholders = ",".join("?" * len(mids))
                vrows = [dict(v) for v in c.execute(
                    f"SELECT id, match_id, created, choice, execution,"
                    f" entertainment, deserved, confidence,"
                    f" COALESCE(voter_tier,'casual') AS voter_tier FROM votes"
                    f" WHERE match_id IN ({placeholders})", mids).fetchall()]
                by_mid = {}
                for v in vrows:
                    by_mid.setdefault(v["match_id"], []).append(v)
                for r in rows:
                    r["votes"] = by_mid.get(r["id"], [])
        return rows

    def vote_rate_stats(self, window_days=7):
        """Compute vote-through rate: what fraction of completed matches
        get voted on? Powers the /api/stats/vote_rate endpoint that lets
        us diagnose the "people run matches but don't vote" problem
        surfaced pre-HN. Returns done/voted counts over the last
        `window_days` plus lifetime, so we can see if UI changes moved
        the needle.

        We measure over completed (status='done') matches only —
        pending/failed matches wouldn't produce a vote either way and
        shouldn't dilute the ratio. `voted=1` flips exactly once per
        match in `record_vote()` (self-play too), so it's a clean
        boolean per match. No PII, no BYOK residue — just two integers
        and a ratio."""
        import time as _time
        since = _time.time() - window_days * 86400
        with self._conn() as c:
            # Window (last N days)
            done_win = c.execute(
                "SELECT COUNT(*) FROM matches"
                " WHERE status='done' AND created >= ?", (since,)).fetchone()[0]
            voted_win = c.execute(
                "SELECT COUNT(*) FROM matches"
                " WHERE status='done' AND voted=1 AND created >= ?",
                (since,)).fetchone()[0]
            # Lifetime
            done_all = c.execute(
                "SELECT COUNT(*) FROM matches WHERE status='done'").fetchone()[0]
            voted_all = c.execute(
                "SELECT COUNT(*) FROM matches"
                " WHERE status='done' AND voted=1").fetchone()[0]
        return {
            "window_days": window_days,
            "window": {"done": done_win, "voted": voted_win,
                       "rate": round(voted_win / done_win, 4) if done_win else 0.0},
            "lifetime": {"done": done_all, "voted": voted_all,
                         "rate": round(voted_all / done_all, 4) if done_all else 0.0},
        }

    def head_to_head(self, a, b, limit=50):
        """Return VOTED done-matches where (model_a,model_b) is exactly the
        {a, b} pair (order-insensitive). Used by the wait-screen H2H card
        to show 'Llama is 2-1 in previous duels vs Qwen'.
        Returns a small aggregate + up to `limit` recent rows."""
        if not a or not b:
            return {"total": 0, "a_wins": 0, "b_wins": 0, "draws": 0,
                    "avg_turns": 0, "recent": []}
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, model_a, model_b, winner_side, method, turns,"
                " sharp, weapon, flip, voted, created FROM matches"
                " WHERE status='done'"
                "   AND ((model_a=? AND model_b=?) OR (model_a=? AND model_b=?))"
                " ORDER BY created DESC LIMIT ?",
                (a, b, b, a, limit)).fetchall()
        rows = [dict(r) for r in rows]
        aw = bw = dr = 0
        turns_total = 0
        for r in rows:
            turns_total += (r.get("turns") or 0)
            side = r.get("winner_side")   # canvas side "a"/"b"/"draw"
            if side == "draw":
                dr += 1
                continue
            flip = bool(r.get("flip"))
            # canvas side -> model_a/model_b axis of THIS row
            model_axis = ("a" if side == "a" else "b")
            if flip:
                model_axis = "b" if model_axis == "a" else "a"
            winner_model = r["model_a"] if model_axis == "a" else r["model_b"]
            if winner_model == a:
                aw += 1
            elif winner_model == b:
                bw += 1
        n = len(rows)
        return {
            "total":     n,
            "a_wins":    aw,
            "b_wins":    bw,
            "draws":     dr,
            "avg_turns": round(turns_total / n, 1) if n else 0,
            "recent":    [{"id": r["id"], "sharp": r["sharp"],
                            "weapon": r["weapon"], "turns": r["turns"]}
                           for r in rows[:8]],
        }

    # ----------------------------------------------------------- voting / elo
    def _get_elo(self, c, model, sharp, weapon, mode="macro", arena="normal",
                 blindfolded=0, spec_fingerprint=None):
        from benchmark import SPEC_FINGERPRINT
        fp = spec_fingerprint or SPEC_FINGERPRINT
        key = (model, sharp, weapon, mode, arena, blindfolded, fp)
        c.execute("INSERT INTO elo (model,sharp,weapon,mode,arena,blindfolded,"
                  "spec_fingerprint,rating) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                  (*key, START_ELO))
        return c.execute("SELECT rating FROM elo WHERE model=? AND sharp=? AND weapon=?"
                         " AND mode=? AND arena=? AND blindfolded=? AND spec_fingerprint=?",
                         key).fetchone()["rating"]

    @staticmethod
    def _unflip_choice(choice, flip):
        """User clicked 'a'/'b' on the CANVAS (green/blue). Translate to the
        model_a/model_b axis stored in the matches row."""
        if choice == "draw":
            return "draw"
        if not flip:
            return choice
        return "a" if choice == "b" else "b"

    def record_vote(self, mid, choice, axes=None, confidence=None,
                    voter_tier="casual"):
        """Claim, insert vote, update ratings and reveal in ONE transaction.

        BEGIN IMMEDIATE also serializes competing processes/connections,
        not just threads sharing this object. A failed write rolls it all back.
        Legacy votes with a missing flag are reconciled without re-rating.
        """
        from voting import vote_fields, elo_delta
        fields = vote_fields(choice, axes, confidence, voter_tier)
        result = {}
        with self._lock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
            if not row or row['status'] != 'done':
                return None
            m = dict(row)
            exists = c.execute("SELECT 1 FROM votes WHERE match_id=?", (mid,)).fetchone()
            if m['voted'] or exists:
                c.execute("UPDATE matches SET voted=1 WHERE id=?", (mid,))
                result['already_voted'] = True
            else:
                c.execute("INSERT INTO votes (id,match_id,created,choice,execution,"
                          "entertainment,deserved,confidence,voter_tier) VALUES (?,?,?,?,?,?,?,?,?)",
                          (uuid.uuid4().hex[:12], mid, time.time(), choice,
                           fields['execution'], fields['entertainment'], fields['deserved'],
                           fields['confidence'], fields['voter_tier']))
                fp = m.get('spec_fingerprint')
                eligible = m.get('ranking_eligible') != 0 and bool(fp) and not m.get('fallback_used')
                if eligible:
                    a, b = m['model_a'], m['model_b']
                    cell = (m['sharp'], m.get('weapon') or 'sword', m.get('mode') or 'macro',
                            m.get('arena') or 'normal', int(m.get('blindfolded') or 0), fp)
                    ratings = {model: self._get_elo(c, model, *cell) for model in sorted({a,b})}
                    picked = self._unflip_choice(choice, bool(m.get('flip')))
                    da, db = (0., 0.) if a == b else elo_delta(ratings[a], ratings[b], picked)
                    for model, delta, outcome in ((a, da, picked), (b, db,
                            {'a':'b','b':'a','draw':'draw'}[picked])):
                        if a == b and model == b and result.get('elo_change'):
                            break
                        win, loss, draw = ((0,0,1) if a == b else
                                          (int(outcome == 'a'), int(outcome == 'b'), int(outcome == 'draw')))
                        c.execute("UPDATE elo SET rating=rating+?,wins=wins+?,losses=losses+?,"
                                  "draws=draws+? WHERE model=? AND sharp=? AND weapon=? AND mode=?"
                                  " AND arena=? AND blindfolded=? AND spec_fingerprint=?",
                                  (delta,win,loss,draw,model,*cell))
                        result.setdefault('elo_change', {})[model] = round(delta, 1)
                else:
                    result.update(elo_change={}, ranking_excluded=True,
                                  exclusion_reason=self._exclusion_reason(m))
                c.execute("UPDATE matches SET voted=1 WHERE id=?", (mid,))
        # Reveal reads a new connection only AFTER commit.
        return {**result, **self.reveal(mid)}

    @staticmethod
    def _exclusion_reason(m):
        """Human-readable why-this-match-isn't-ranked string."""
        pol = m.get("fallback_policy") or "operational"
        if pol == "demo":
            return "demo match (scripted fighters) — not ranked"
        if pol == "strict" and m.get("fallback_used"):
            return ("strict fallback policy: a provider fallback occurred, "
                    "so this match is excluded from rankings")
        return "excluded from rankings"

    def reveal(self, mid):
        m = self.get_match(mid)
        flip = bool(m.get("flip"))
        # winner_side in the DB is canvas-side (a=green, b=blue).
        # The 'engine_winner_side' returned here is *also* canvas-side because
        # that's what the user sees and votes on. The reveal payload includes
        # the canvas→model mapping so the UI can show "Fighter A (green) was X".
        canvas_a_model = m["model_b"] if flip else m["model_a"]
        canvas_b_model = m["model_a"] if flip else m["model_b"]
        return {
            "model_a": m["model_a"],          # the user's first pick
            "model_b": m["model_b"],          # the user's second pick
            "canvas_a_model": canvas_a_model, # who fought as GREEN on the canvas
            "canvas_b_model": canvas_b_model, # who fought as BLUE on the canvas
            "engine_winner_side": m["winner_side"],
            "method": m["method"],
            "flip": flip,
            "weapon": m.get("weapon") or "sword",
            "commentary": m.get("commentary") or "",
        }

    # ============================================================
    # Tournaments
    # ============================================================
    def create_tournament(self, name, models, weapon, sharp, arena, mode,
                          billing=None, return_info=False):
        """Create a bracket, optionally binding its private paid-account context.

        Credit is *not* deducted here.  A new paid bracket must have enough
        balance for its conservative whole-bracket quote, preventing an
        avoidable mid-bracket stall.  Each actual fight is still reserved by
        the worker through ``create_match(... billing=...)`` immediately before
        its brain is constructed, so concurrent spending cannot overdraw the
        account.  The billing row preserves verified identity and the original
        roster quote after a process restart.
        """
        tid = uuid.uuid4().hex[:12]
        if billing is not None:
            paid = bool((billing.get("quote") or {}).get("platform_paid"))
            if paid and not billing.get("email_verified"):
                raise BillingError("paid tournament requires a verified Google identity",
                                   401, "authentication_required")
            if not paid:
                # Free/scripted brackets never need a private billing row.
                # Use the same anonymous path as the HTTP endpoint.
                billing = None
        with self._lock, self._conn() as c:
            if billing is not None:
                c.execute("BEGIN IMMEDIATE")
                existing = c.execute(
                    "SELECT * FROM tournament_billing"
                    " WHERE user_id=? AND idempotency_key=?",
                    (billing["user_id"], billing["idempotency_key"])).fetchone()
                if existing is not None:
                    if existing["request_hash"] != billing["request_hash"]:
                        raise BillingError("idempotency key was used for a different tournament",
                                           409, "idempotency_conflict")
                    if return_info:
                        return {"tournament_id": existing["tournament_id"],
                                "created": False}
                    return existing["tournament_id"]
                required = (billing.get("quote") or {}).get("total_credits")
                if isinstance(required, bool) or not isinstance(required, int) \
                        or required <= 0:
                    raise BillingError("invalid paid-tournament credit quote",
                                       400, "invalid_credit_quote")
                self._ensure_profile_conn(c, billing["user_id"],
                                          billing.get("email"), True)
                profile = c.execute(
                    "SELECT credits FROM profiles WHERE id=?",
                    (billing["user_id"],)).fetchone()
                if profile is None or int(profile["credits"]) < required:
                    raise InsufficientCredits()
            c.execute(
                "INSERT INTO tournaments (id, created, name, size, weapon,"
                " sharp, arena, mode, status, current_round, models)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (tid, time.time(), name, len(models), weapon,
                 ",".join(sharp), arena, mode, "queued", 0,
                 json.dumps(models)))
            if billing is not None:
                self._ensure_profile_conn(c, billing["user_id"],
                                          billing.get("email"),
                                          billing.get("email_verified", False))
                c.execute(
                    "INSERT INTO tournament_billing"
                    "(tournament_id,user_id,email,email_verified,quote,request_hash,idempotency_key)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (tid, billing["user_id"], billing.get("email"),
                     int(bool(billing.get("email_verified"))),
                     json.dumps(billing.get("quote") or {}),
                     billing["request_hash"], billing["idempotency_key"]))
        if return_info:
            return {"tournament_id": tid, "created": True}
        return tid

    def get_tournament_billing(self, tid):
        with self._conn() as c:
            row = c.execute("SELECT * FROM tournament_billing WHERE tournament_id=?",
                            (tid,)).fetchone()
            if not row:
                return None
            out = dict(row)
            try:
                out["quote"] = json.loads(out.get("quote") or "{}")
            except (TypeError, ValueError):
                out["quote"] = {}
            return out

    def abort_tournament_billing(self, tid):
        """Close a stopped bracket without refunding actual provider usage.

        Queued fights can be refunded in full.  Error fights are settled from
        their persisted paid-call counters when available; without a usage
        marker they consume the hold conservatively.  Running fights are left
        for ``run_simulation`` to settle from provider usage.
        """
        with self._lock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            rows = c.execute(
                "SELECT mc.match_id FROM match_charges mc JOIN matches m ON m.id=mc.match_id"
                " WHERE mc.tournament_id=? AND mc.status='reserved'"
                " AND m.status IN ('queued','error')", (tid,)).fetchall()
            refunded = 0
            for match_row in rows:
                mid = match_row["match_id"]
                match = c.execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
                charge = c.execute(
                    "SELECT * FROM match_charges WHERE match_id=? AND status='reserved'",
                    (mid,)).fetchone()
                if match is None or charge is None:
                    continue
                if match["status"] == "queued":
                    charged = 0
                elif not match["billing_usage_recorded"]:
                    charged = int(charge["reserved_cost"])
                else:
                    charged = 0
                    for slot in ("a", "b"):
                        prov_side = slot
                        if match["flip"]:
                            prov_side = "b" if slot == "a" else "a"
                        if int(match[f"paid_calls_{prov_side}"] or 0) > 0:
                            charged += int(charge[f"cost_{slot}"] or 0)
                result = self._settle_match_charge_conn(c, mid, charged)
                refunded += int(result.get("refunded_cost") or 0)
            c.execute("UPDATE tournament_billing SET status='aborted',"
                      " updated_at=CURRENT_TIMESTAMP WHERE tournament_id=?", (tid,))
            return {"tournament_id": tid, "refunded_cost": refunded}

    def set_tournament_status(self, tid, status, error=None):
        with self._lock, self._conn() as c:
            c.execute("UPDATE tournaments SET status=?, error=? WHERE id=?",
                      (status, error, tid))

    def set_tournament_round(self, tid, round_n):
        with self._lock, self._conn() as c:
            c.execute("UPDATE tournaments SET current_round=? WHERE id=?",
                      (round_n, tid))

    def finish_tournament(self, tid, winner_model):
        with self._lock, self._conn() as c:
            c.execute("UPDATE tournaments SET status='done', winner_model=?"
                      " WHERE id=?", (winner_model, tid))

    def get_tournament(self, tid):
        with self._conn() as c:
            r = c.execute("SELECT * FROM tournaments WHERE id=?",
                          (tid,)).fetchone()
            if not r:
                return None
            t = dict(r)
            t["models"] = json.loads(t["models"]) if t.get("models") else []
            matches = c.execute(
                "SELECT * FROM tournament_matches WHERE tournament_id=?"
                " ORDER BY round, slot", (tid,)).fetchall()
            t["matches"] = [dict(m) for m in matches]
        return t

    def recent_tournaments(self, limit=20):
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, name, status, winner_model, size, weapon,"
                " current_round, created FROM tournaments"
                " ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def add_tournament_match(self, tid, round_n, slot, model_a, model_b):
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO tournament_matches"
                      " (tournament_id, round, slot, model_a, model_b)"
                      " VALUES (?,?,?,?,?)",
                      (tid, round_n, slot, model_a, model_b))

    def bind_tournament_match(self, tid, round_n, slot, match_id):
        with self._lock, self._conn() as c:
            c.execute("UPDATE tournament_matches SET match_id=?"
                      " WHERE tournament_id=? AND round=? AND slot=?",
                      (match_id, tid, round_n, slot))

    def set_tournament_match_winner(self, tid, round_n, slot, winner_model):
        with self._lock, self._conn() as c:
            c.execute("UPDATE tournament_matches SET winner_model=?"
                      " WHERE tournament_id=? AND round=? AND slot=?",
                      (winner_model, tid, round_n, slot))

    def objective_leaderboard(self, sharp=None, weapon=None, mode=None,
                              arena=None, blindfolded=None, spec_fingerprint=None, public_only=False):
        """Same engine outcomes/population as model_stats; sorted by damage."""
        rows = self.model_stats(sharp, weapon, mode, arena, blindfolded,
                                spec_fingerprint, public_only)
        return sorted(rows, key=lambda r: -(r["damage_per_turn"] or 0))

    def preference_pairs(self, sharp=None, weapon=None, mode=None, arena=None,
                         blindfolded=None, tier=None, spec_fingerprint=None, public_only=False):
        """Voted matches as `(model_a, model_b, flip, choice)` rows.

        This is the input to the Bradley-Terry fit (action-plan §5). It
        returns the RAW per-match vote rows rather than pre-aggregated
        counts, because the rating model needs to resample matches for its
        bootstrap intervals — you cannot bootstrap from a summary.

        Only ranking-eligible, finished, voted matches are included: the
        same exclusion rules the Elo path applies.
        """
        with self._conn() as c:
            where, params = ["m.status='done'", "m.voted=1"], []
            from benchmark import SPEC_FINGERPRINT
            where.append("m.spec_fingerprint=?")
            params.append(spec_fingerprint or SPEC_FINGERPRINT)
            if public_only:
                where.append("(m.blind=0 OR m.voted=1)")
            if tier in ("casual", "expert"):
                # §6: expert and casual votes are stored separately and are
                # never pooled silently. See docs/API.md.
                where.append("COALESCE(v.voter_tier,'casual')=?")
                params.append(tier)
            if sharp:
                where.append("m.sharp=?"); params.append(sharp)
            if weapon:
                where.append("m.weapon=?"); params.append(weapon)
            if mode:
                where.append("m.mode=?"); params.append(mode)
            if arena:
                where.append("m.arena=?"); params.append(arena)
            if blindfolded is not None:
                where.append("m.blindfolded=?")
                params.append(int(bool(blindfolded)))
            # One row per match: the tactical vote is the ranked axis, so a
            # match with several vote rows (older data) still counts once —
            # we take the most recent vote for that match.
            rows = c.execute(
                "SELECT m.model_a, m.model_b, m.flip, v.choice,"
                "       (COALESCE(m.ranking_eligible, 1) AND NOT COALESCE(m.fallback_used,0)) AS ranking_eligible,"
                "       m.created, m.match_length"
                " FROM matches m JOIN votes v ON v.match_id = m.id"
                " WHERE " + " AND ".join(where) +
                " GROUP BY m.id HAVING v.created = MAX(v.created)"
                " ORDER BY m.created", params).fetchall()
        return [dict(r) for r in rows]

    # Columns the data-quality classifier needs (data_quality.py). Kept as a
    # module constant so the Supabase mirror selects exactly the same set.
    QUALITY_COLUMNS = (
        "id, created, status, model_a, model_b, flip, sharp, weapon, mode,"
        " arena, blindfolded, benchmark_version, fallback_policy,"
        " model_used_a, model_used_b, provider_used_a, provider_used_b,"
        " fallback_used, ranking_eligible, prompt_tokens_a, prompt_tokens_b,"
        " completion_tokens_a, completion_tokens_b, api_calls_a, api_calls_b,"
        " usage_complete_a, usage_complete_b, physics_version, prompt_version, spec_fingerprint,"
        " damage_dealt_a, damage_dealt_b, hits_landed_a, hits_landed_b,"
        " hits_attempted_a, hits_attempted_b, fallback_turns_a, fallback_turns_b,"
        " latency_ms_a, latency_ms_b, invalid_actions_a, invalid_actions_b,"
        " winner_side, method, turns, max_turns, avg_distance, voted"
    )

    def quality_rows(self, sharp=None, weapon=None, mode=None, arena=None,
                     blindfolded=None, limit=None, spec_fingerprint=None, public_only=False, metrics_only=False):
        """Finished match rows, provenance columns only, for data-quality
        labelling (next-step priority 2). Same five-axis filter as the
        leaderboards so the labels describe the cell being displayed."""
        with self._conn() as c:
            where, params = ["status='done'"], []
            from benchmark import SPEC_FINGERPRINT
            where.append("spec_fingerprint=?")
            params.append(spec_fingerprint or SPEC_FINGERPRINT)
            if public_only:
                where.append("(blind=0 OR voted=1)")
            if sharp:  where.append("sharp=?");  params.append(sharp)
            if weapon: where.append("weapon=?"); params.append(weapon)
            if mode:   where.append("mode=?");   params.append(mode)
            if arena:  where.append("arena=?");  params.append(arena)
            if blindfolded is not None:
                where.append("blindfolded=?")
                params.append(int(bool(blindfolded)))
            if metrics_only:
                where.append("damage_dealt_a IS NOT NULL")
            params.append(-1 if limit is None else int(limit))
            rows = c.execute(
                "SELECT " + self.QUALITY_COLUMNS + " FROM matches WHERE "
                + " AND ".join(where) + " ORDER BY created ASC LIMIT ?",
                params).fetchall()
        return [dict(r) for r in rows]

    def model_stats(self, sharp=None, weapon=None, mode=None, arena=None,
                    blindfolded=None, spec_fingerprint=None, public_only=False):
        """Descriptive metrics over exactly the metric-bearing quality population."""
        from model_metrics import aggregate_metrics
        rows = self.quality_rows(sharp, weapon, mode, arena, blindfolded,
                                 spec_fingerprint=spec_fingerprint,
                                 public_only=public_only, metrics_only=True)
        mids = [r["id"] for r in rows if r.get("id") is not None]
        votes = {}
        if mids:
            with self._conn() as c:
                for i in range(0, len(mids), 500):
                    chunk = mids[i:i + 500]
                    ph = ",".join("?" for _ in chunk)
                    for v in c.execute(
                        f"SELECT match_id, choice FROM votes WHERE match_id IN ({ph})"
                        " ORDER BY created, id",
                        chunk,
                    ):
                        votes[v["match_id"]] = v["choice"]
        return aggregate_metrics(rows, votes)

    def leaderboard(self, sharp=None, weapon=None, mode=None, arena=None,
                    blindfolded=None, spec_fingerprint=None, public_only=False, pooled=False):
        """Only one spec fingerprint per response; legacy aggregates are opt-in."""
        from benchmark import SPEC_FINGERPRINT
        fp = spec_fingerprint or SPEC_FINGERPRINT
        where, params = ['spec_fingerprint=?'], [fp]
        filters = (('sharp',sharp),('weapon',weapon),('mode',mode),('arena',arena),
                   ('blindfolded',None if blindfolded is None else int(blindfolded)))
        for key, value in filters:
            if value is not None:
                where.append(key+'=?'); params.append(value)
        with self._conn() as c:
            if not pooled:
                rows = c.execute('SELECT * FROM elo WHERE '+' AND '.join(where)+
                                 ' ORDER BY rating DESC',params).fetchall()
            else:
                rows = c.execute("SELECT model,'ALL' AS sharp,'ALL' AS weapon,"
                                 "'ALL' AS mode,'ALL' AS arena,'mixed' AS blindfolded,1 AS pooled,"
                                 "spec_fingerprint,AVG(rating) AS rating,SUM(wins) AS wins,"
                                 "SUM(losses) AS losses,SUM(draws) AS draws FROM elo WHERE " +
                                 ' AND '.join(where)+' GROUP BY model ORDER BY rating DESC',params).fetchall()
        return [dict(r) for r in rows]
