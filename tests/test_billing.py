"""Billing/admission tests using only throwaway SQLite and fake identities.

No Stripe, Supabase, or provider network calls are made here.
"""
import json
import threading
from types import SimpleNamespace

import pytest

import conftest

conftest.init_pygame()

from billing import (  # noqa: E402
    AuthenticationRequired, BillingError, authorize_match, authorize_tournament,
    finalize_match, fighter_billing_contexts, storage_billing_context,
    tournament_storage_context, wait_for_match_provider_calls,
)
from model_access import quote_for_models, quote_tournament  # noqa: E402
from storage import LocalStorage  # noqa: E402


PAID = "openai/gpt-4o-mini"
GROQ = "groq:llama-3.1-8b-instant"
FREE = "google/gemma-4-31b-it:free"


@pytest.fixture
def paid_prices(monkeypatch):
    monkeypatch.setenv("STICKBLADE_PAID_CREDIT_COSTS_JSON", json.dumps({
        PAID: 20,
        GROQ: 30,
    }))
    monkeypatch.setenv("STICKBLADE_MODEL_ACCESS_JSON", "{}")


@pytest.fixture
def store(tmp_path):
    return LocalStorage(str(tmp_path))


def purchase(store, user="u1", credits=100, suffix="1"):
    return store.record_credit_purchase(
        user_id=user, event_id=f"event-{suffix}",
        checkout_session_id=f"session-{suffix}", pack_id="pack",
        amount_minor=100, currency="usd", credits=credits,
    )


def request_for(a=PAID, b="mock:duelist", seed=7):
    return SimpleNamespace(
        model_a=a, model_b=b, sharp=["tip"], blind=True, mode="macro",
        weapon="sword", arena="normal", blindfolded=False,
        match_length="sprint", fallback_policy="strict", seed=seed, flip=None,
    )


def paid_match(store, *, a=PAID, b="mock:duelist", key="key-1", mid="m1",
               user="u1", seed=7, flip=None):
    req = request_for(a, b, seed)
    req.flip = flip
    quote = quote_for_models(a, b, byok=False)
    context = storage_billing_context(
        quote, {"id": user, "email": "u@example.com", "email_verified": True},
        req, seed, key)
    info = store.create_match(
        a, b, ["tip"], True, seed=seed, match_id=mid,
        billing=context, return_info=True,
    )
    return info, context


def make_paid_tournament(store):
    models = [PAID, "mock:duelist", "mock:berserker", "bot:pro"]
    quote = quote_tournament(models)
    req = SimpleNamespace(
        name="Paid bracket", models=models, weapon="sword", sharp=["tip"],
        arena="normal", mode="macro",
    )
    context = tournament_storage_context(
        quote, {"id": "u1", "email": "u@example.com", "email_verified": True},
        req, f"t-key-{req.name}",
    )
    info = store.create_tournament(
        req.name, models, req.weapon, req.sharp, req.arena, req.mode,
        billing=context, return_info=True,
    )
    return info["tournament_id"]


def test_free_and_scripted_quotes_stay_anonymous(paid_prices):
    quote = quote_for_models("mock:duelist", "bot:pro")
    assert quote["platform_paid"] is False
    assert quote["total_credits"] == 0
    assert quote["paid_slots"] == []
    free_quote = quote_for_models(FREE, "mock:duelist")
    assert free_quote["platform_paid"] is False
    assert quote_for_models("openrouter/free", "mock:duelist")["platform_paid"] is False

    class Req:
        headers = {}

    auth = authorize_match(Req(), "mock:duelist", "bot:pro")
    assert auth["user"] is None
    tournament = authorize_tournament(
        Req(), ["mock:duelist", "mock:berserker", "bot:pro", "bot:random"])
    assert tournament["user"] is None
    assert tournament["platform_paid"] is False


def test_invalid_paid_override_does_not_fallback_to_global_price(monkeypatch, paid_prices):
    from model_access import ModelAccessError, access_for

    monkeypatch.setenv("STICKBLADE_MODEL_ACCESS_JSON", json.dumps({
        PAID: {"tier": "paid", "credit_cost": 0},
    }))
    with pytest.raises(ModelAccessError) as exc:
        access_for(PAID)
    assert exc.value.code == "billing_configuration_error"


def test_paid_match_requires_verified_google_identity(monkeypatch, paid_prices):
    class Req:
        headers = {"authorization": "Bearer session-token"}

    monkeypatch.setattr("billing.verify_google_user", lambda token: {
        "id": "u1", "email": "u@example.com", "email_verified": True,
    })
    auth = authorize_match(Req(), PAID, "mock:duelist")
    assert auth["user"]["id"] == "u1"
    assert auth["total_credits"] == 20

    class Anonymous:
        headers = {}

    with pytest.raises(AuthenticationRequired):
        authorize_match(Anonymous(), PAID, "mock:duelist")

    # A user-writable metadata flag is not proof of a verified Google email.
    from billing import _email_verified
    assert not _email_verified({"user_metadata": {"email_verified": True}})
    assert _email_verified({"email_confirmed_at": "2026-01-01T00:00:00Z"})


def test_byok_openrouter_is_direct_but_groq_still_uses_platform_credit(
        monkeypatch, paid_prices):
    quote = quote_for_models(PAID, "mock:duelist", byok=True)
    assert quote["platform_paid"] is False
    assert quote["byok_slots"] == ["a"]

    mixed = quote_for_models(PAID, GROQ, byok=True)
    assert mixed["platform_paid"] is True
    assert mixed["total_credits"] == 30
    assert mixed["byok_slots"] == ["a"]
    assert mixed["paid_slots"][0]["slot"] == "b"


def test_reservation_is_atomic_and_idempotent(store, paid_prices):
    purchase(store)
    info, context = paid_match(store)
    assert info["created"] is True
    assert store.get_credit_balance("u1") == 80
    assert store.get_match_charge("m1")["status"] == "reserved"

    # Same user/key and semantic request returns the original row, even if a
    # caller generated a different candidate match ID.
    retry = store.create_match(
        PAID, "mock:duelist", ["tip"], True, seed=7, match_id="other",
        billing=context, return_info=True,
    )
    assert retry["match_id"] == "m1" and retry["created"] is False
    assert store.get_credit_balance("u1") == 80
    assert store.get_match("other") is None

    changed = dict(context)
    changed["request_hash"] = "different-request"
    with pytest.raises(BillingError) as exc:
        store.create_match(
            PAID, "mock:duelist", ["tip"], True, seed=7, match_id="other",
            billing=changed, return_info=True,
        )
    assert exc.value.status_code == 409
    assert store.get_credit_balance("u1") == 80


def test_insufficient_credits_rolls_back_match_and_reservation(store, paid_prices):
    purchase(store, credits=10)
    with pytest.raises(Exception) as exc:
        paid_match(store)
    assert getattr(exc.value, "status_code", None) == 402
    assert store.get_match("m1") is None
    assert store.get_credit_balance("u1") == 10
    assert store.get_match_charge("m1") is None


def test_settlement_refunds_unused_slot_and_is_idempotent(store, paid_prices):
    purchase(store, credits=100)
    paid_match(store, a=PAID, b=GROQ, key="key-both", mid="m-both")
    assert store.get_credit_balance("u1") == 50
    result = finalize_match(
        store, "m-both", store.get_match("m-both"), None,
        {"paid_calls_a": 1, "paid_calls_b": 0},
    )
    assert result["charged_cost"] == 20
    assert result["refunded_cost"] == 30
    assert store.get_credit_balance("u1") == 80
    again = finalize_match(
        store, "m-both", store.get_match("m-both"), None,
        {"paid_calls_a": 1, "paid_calls_b": 0},
    )
    assert again["duplicate"] is True
    assert store.get_credit_balance("u1") == 80


def test_settlement_uses_canvas_sides_when_flipped(store, paid_prices):
    purchase(store)
    paid_match(store, key="key-flip", mid="m-flip", flip=True)
    store.set_flip("m-flip", True)
    row = store.get_match("m-flip")
    # Fighter A is the original model_b; fighter B is original model_a.
    result = finalize_match(
        store, "m-flip", row, None,
        {"paid_calls_a": 0, "paid_calls_b": 1},
    )
    assert result["charged_cost"] == 20
    assert store.get_credit_balance("u1") == 80


def test_cancel_queued_refunds_but_running_cancel_settles_actual_usage(
        store, paid_prices):
    purchase(store)
    paid_match(store, key="key-q", mid="m-q")
    assert store.cancel_match("m-q") is True
    assert store.get_credit_balance("u1") == 100
    assert store.get_match_charge("m-q")["status"] == "refunded"

    paid_match(store, key="key-r", mid="m-r")
    store.set_status("m-r", "running")
    assert store.cancel_match("m-r") is True
    assert store.get_match_charge("m-r")["status"] == "reserved"
    result = finalize_match(
        store, "m-r", store.get_match("m-r"), None,
        {"paid_calls_a": 1, "paid_calls_b": 0},
    )
    assert result["charged_cost"] == 20
    assert store.get_credit_balance("u1") == 80


def test_cleanup_settles_queued_and_running_holds(store, paid_prices):
    purchase(store)
    paid_match(store, key="key-cq", mid="m-cq")
    paid_match(store, key="key-cr", mid="m-cr")
    store.set_status("m-cr", "running")
    store.cleanup_stale_matches("test restart")
    assert store.get_match("m-cq")["status"] == "error"
    assert store.get_match("m-cr")["status"] == "error"
    assert store.get_match_charge("m-cq")["status"] == "refunded"
    assert store.get_match_charge("m-cr")["status"] == "settled"
    # One queued hold was refunded; the unrecorded running hold was consumed.
    assert store.get_credit_balance("u1") == 80


def test_cleanup_reconciles_done_row_with_reserved_hold(store, paid_prices):
    purchase(store)
    paid_match(store, a=PAID, b=GROQ, key="key-done", mid="m-done")
    store.set_status("m-done", "done")
    store.set_provenance("m-done", {
        "paid_calls_a": 1, "paid_calls_b": 0,
        "api_calls_a": 1, "api_calls_b": 0,
    })
    store.cleanup_stale_matches("test restart")
    charge = store.get_match_charge("m-done")
    assert charge["status"] == "partial"
    assert charge["charged_cost"] == 20
    assert store.get_credit_balance("u1") == 80


def test_free_tournament_billing_context_stays_anonymous(store):
    models = ["mock:duelist", "mock:berserker", "bot:pro", "bot:random"]
    quote = quote_tournament(models)
    req = SimpleNamespace(
        name="Free bracket", models=models, weapon="sword", sharp=["tip"],
        arena="normal", mode="macro",
    )
    context = tournament_storage_context(quote, None, req, "free-key")
    info = store.create_tournament(
        req.name, models, req.weapon, req.sharp, req.arena, req.mode,
        billing=context, return_info=True,
    )
    assert info["created"] is True
    assert store.get_tournament(info["tournament_id"])["status"] == "queued"
    assert store.get_tournament_billing(info["tournament_id"]) is None


def test_paid_tournament_admission_checks_conservative_balance(store, paid_prices):
    models = [PAID, "mock:duelist", "mock:berserker", "bot:pro"]
    quote = quote_tournament(models)
    req = SimpleNamespace(
        name="Balance check", models=models, weapon="sword", sharp=["tip"],
        arena="normal", mode="macro",
    )
    context = tournament_storage_context(
        quote, {"id": "u1", "email": "u@example.com", "email_verified": True},
        req, "balance-key",
    )
    with pytest.raises(Exception) as exc:
        store.create_tournament(
            req.name, models, req.weapon, req.sharp, req.arena, req.mode,
            billing=context, return_info=True,
        )
    assert getattr(exc.value, "status_code", None) == 402
    with store._conn() as c:
        assert c.execute("SELECT count(*) AS n FROM tournaments").fetchone()["n"] == 0
        assert c.execute("SELECT count(*) AS n FROM tournament_billing").fetchone()["n"] == 0

    # The exact conservative admission amount is accepted; individual fights
    # still reserve and settle their actual two-slot cost later.
    purchase(store, credits=quote["total_credits"])
    info = store.create_tournament(
        req.name, models, req.weapon, req.sharp, req.arena, req.mode,
        billing=context, return_info=True,
    )
    assert info["created"] is True
    assert store.get_credit_balance("u1") == quote["total_credits"]


def test_cleanup_recovers_tournament_interrupted_before_first_fight(store, paid_prices):
    purchase(store)
    tid = make_paid_tournament(store)
    store.cleanup_stale_matches("test restart")
    assert store.get_tournament(tid)["status"] == "error"
    assert store.get_tournament_billing(tid)["status"] == "aborted"
    assert store.get_credit_balance("u1") == 100


def test_abort_tournament_preserves_unrecorded_error_usage(store, paid_prices):
    purchase(store)
    tid = make_paid_tournament(store)
    user = {"id": "u1", "email": "u@example.com", "email_verified": True}

    def add_error_fight(slot, mid, recorded):
        req = request_for()
        quote = quote_for_models(PAID, "mock:duelist", byok=False)
        context = storage_billing_context(
            quote, user, req, 7, f"tournament:{tid}:1:{slot}")
        context["tournament_id"] = tid
        store.create_match(
            PAID, "mock:duelist", ["tip"], False, seed=7, match_id=mid,
            billing=context, return_info=True,
        )
        store.add_tournament_match(tid, 1, slot, PAID, "mock:duelist")
        store.set_status(mid, "error", "worker crashed")
        if recorded:
            store.set_provenance(mid, {"paid_calls_a": 0, "paid_calls_b": 0})

    add_error_fight(0, "m-error-unknown", recorded=False)
    add_error_fight(1, "m-error-zero", recorded=True)
    result = store.abort_tournament_billing(tid)
    # The unknown error consumed its 20-credit hold. The explicitly recorded
    # zero-usage error was refunded. Neither path invents a free provider call.
    assert store.get_match_charge("m-error-unknown")["charged_cost"] == 20
    assert store.get_match_charge("m-error-zero")["status"] == "refunded"
    assert store.get_credit_balance("u1") == 80
    assert result["refunded_cost"] == 20


def test_tournament_fight_reserves_before_simulation(store, paid_prices, monkeypatch):
    import workers

    models = [PAID, "mock:duelist", "mock:berserker", "bot:pro"]
    quote = quote_tournament(models)
    req = SimpleNamespace(
        name="Paid bracket", models=models, weapon="sword", sharp=["tip"],
        arena="normal", mode="macro",
    )
    context = tournament_storage_context(
        quote, {"id": "u1", "email": "u@example.com", "email_verified": True},
        req, "t-key")
    purchase(store)
    info = store.create_tournament(
        req.name, models, req.weapon, req.sharp, req.arena, req.mode,
        billing=context, return_info=True,
    )
    tid = info["tournament_id"]
    purchase(store)
    store.add_tournament_match(tid, 1, 0, PAID, "mock:duelist")
    monkeypatch.setattr(workers, "store", store)
    observed = []
    created = []

    def fake_simulation(mid):
        created.append(mid)
        charge = store.get_match_charge(mid)
        observed.append((charge["status"], store.get_credit_balance("u1")))
        assert charge["tournament_id"] == tid
        store.set_status(mid, "done")
        with store._conn() as c:
            c.execute("UPDATE matches SET winner_side='a' WHERE id=?", (mid,))
        store.settle_match_charge(mid, 20)

    monkeypatch.setattr(workers, "run_simulation", fake_simulation)
    winner = workers._run_one_tournament_match(
        store.get_tournament(tid), 1, 0, PAID, "mock:duelist")
    assert winner == PAID
    assert observed == [("reserved", 80)]
    assert len(created) == 1
    assert store.get_match_charge(created[0])["status"] == "settled"
    assert store.get_credit_balance("u1") == 80


def test_paid_fallback_requires_selected_authorized_model(store, paid_prices):
    from brains import OpenRouterBrain

    base = {
        "platform_paid": True, "byok": False,
        "allowed_paid_models": [PAID],
        "model_a": PAID, "model_b": "mock:duelist",
        "cost_a": 20, "cost_b": 0, "reserved_cost": 20,
    }
    contexts = fighter_billing_contexts(base, "m", PAID, "mock:duelist", False)
    brain = object.__new__(OpenRouterBrain)
    brain.model = PAID
    brain._billing = contexts["fighters"][1]
    brain._record_provider_call()
    assert brain._billing["tracker"]["calls"] == 1

    brain.model = GROQ
    with pytest.raises(BillingError) as exc:
        brain._record_provider_call()
    assert exc.value.code == "paid_model_not_authorized"
    assert brain._billing["tracker"]["calls"] == 1


def test_idempotency_distinguishes_byok_and_platform_payment(store, paid_prices):
    purchase(store, credits=100)
    req = request_for(PAID, GROQ)
    plain_quote = quote_for_models(PAID, GROQ, byok=False)
    byok_quote = quote_for_models(PAID, GROQ, byok=True)
    user = {"id": "u1", "email": "u@example.com", "email_verified": True}
    plain = storage_billing_context(plain_quote, user, req, 7, "shared-key")
    direct = storage_billing_context(byok_quote, user, req, 7, "shared-key")
    assert plain["request_hash"] != direct["request_hash"]
    store.create_match(
        PAID, GROQ, ["tip"], True, seed=7, match_id="m-route",
        billing=plain, return_info=True,
    )
    with pytest.raises(BillingError) as exc:
        store.create_match(
            PAID, GROQ, ["tip"], True, seed=7, match_id="m-other-route",
            billing=direct, return_info=True,
        )
    assert exc.value.status_code == 409
    assert store.get_credit_balance("u1") == 50


def test_payment_purchase_is_exactly_once_and_rejects_conflicts(store):
    first = purchase(store)
    assert first["credits_granted"] == 100
    duplicate = purchase(store)
    assert duplicate["duplicate"] is True
    assert store.get_credit_balance("u1") == 100
    with pytest.raises(BillingError) as exc:
        store.record_credit_purchase(
            user_id="u1", event_id="event-other", checkout_session_id="session-1",
            pack_id="pack", amount_minor=101, currency="usd", credits=100,
        )
    assert exc.value.code == "payment_conflict"
    assert store.get_credit_balance("u1") == 100
    with pytest.raises(BillingError) as exc:
        store.record_credit_purchase(
            user_id="u1", event_id="event-1", checkout_session_id="session-2",
            pack_id="pack", amount_minor=100, currency="usd", credits=100,
        )
    assert exc.value.code == "payment_conflict"
    assert store.get_credit_balance("u1") == 100

    # A later Stripe event for the same Checkout session is a duplicate,
    # even though its event ID differs.  It must not grant twice or turn a
    # normal Stripe retry into a conflict.
    duplicate_async = store.record_credit_purchase(
        user_id="u1", event_id="event-async", checkout_session_id="session-1",
        pack_id="pack", amount_minor=100, currency="usd", credits=100,
    )
    assert duplicate_async["duplicate"] is True
    assert duplicate_async["credits_granted"] == 0
    assert store.get_credit_balance("u1") == 100


def stripe_event(monkeypatch, event):
    import billing

    class Webhook:
        @staticmethod
        def construct_event(payload, signature, secret):
            return event

    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "test-webhook-secret")
    monkeypatch.setenv("STRIPE_CREDIT_PACKS_JSON", json.dumps([{
        "id": "pack", "price_id": "price_test", "credits": 100,
        "amount_minor": 100, "currency": "usd",
    }]))
    monkeypatch.setattr(
        billing, "_stripe", lambda: SimpleNamespace(Webhook=Webhook))


def checkout_session(**overrides):
    session = {
        "id": "cs_test", "mode": "payment", "payment_status": "paid",
        "client_reference_id": "u1", "amount_total": 100, "currency": "usd",
        "metadata": {"user_id": "u1", "pack_id": "pack"},
    }
    session.update(overrides)
    return session


def test_stripe_webhook_grants_once_and_validates_metadata(store, monkeypatch):
    import billing

    event = {
        "id": "evt_completed", "type": "checkout.session.completed",
        "data": {"object": checkout_session()},
    }
    stripe_event(monkeypatch, event)
    first = billing.handle_stripe_webhook(store, b"payload", "signature")
    assert first["credits_granted"] == 100
    event["id"] = "evt_async_succeeded"
    event["type"] = "checkout.session.async_payment_succeeded"
    duplicate = billing.handle_stripe_webhook(store, b"payload", "signature")
    assert duplicate["duplicate"] is True
    assert duplicate["credits_granted"] == 0
    assert store.get_credit_balance("u1") == 100

    bad_event = {
        "id": "evt_bad", "type": "checkout.session.completed",
        "data": {"object": checkout_session(
            client_reference_id="u1",
            metadata={"user_id": "someone-else", "pack_id": "pack"})},
    }
    stripe_event(monkeypatch, bad_event)
    with pytest.raises(BillingError) as exc:
        billing.handle_stripe_webhook(store, b"payload", "signature")
    assert exc.value.code == "invalid_checkout_session"
    assert store.get_credit_balance("u1") == 100


def test_stripe_webhook_rejects_amount_mismatch(store, monkeypatch):
    import billing

    event = {
        "id": "evt_wrong_amount", "type": "checkout.session.completed",
        "data": {"object": checkout_session(amount_total=101)},
    }
    stripe_event(monkeypatch, event)
    with pytest.raises(BillingError) as exc:
        billing.handle_stripe_webhook(store, b"payload", "signature")
    assert exc.value.code == "checkout_amount_mismatch"
    assert store.get_credit_balance("u1") == 0


def test_worker_refuses_restarted_byok_match_without_user_key(
        store, paid_prices, monkeypatch):
    import main
    import workers

    mid = store.create_match(
        PAID, "mock:duelist", ["tip"], byok_requested=True)
    assert store.get_match(mid)["byok_requested"] == 1
    monkeypatch.setattr(workers, "store", store)
    monkeypatch.setattr(workers, "MATCH_API_KEYS", {})
    monkeypatch.setattr(workers, "MATCH_MODES", {})
    monkeypatch.setattr(workers, "MATCH_FLIP", {})

    def forbidden_match(*args, **kwargs):
        raise AssertionError("provider brain must not be constructed")

    monkeypatch.setattr(main, "Match", forbidden_match)
    workers.run_simulation(mid)
    row = store.get_match(mid)
    assert row["status"] == "error"
    assert "BYOK key unavailable" in row["error"]


def test_worker_charge_lookup_failure_does_not_refund_running_usage(
        store, paid_prices, monkeypatch):
    import workers

    purchase(store)
    info, _ = paid_match(store, key="key-charge-read-failure", mid="m-charge-read-failure")
    mid = info["match_id"]
    store.set_status(mid, "running")
    real_store = store

    class ChargeReadFailure:
        def __init__(self):
            self.failed = False

        def __getattr__(self, name):
            return getattr(real_store, name)

        def get_match_charge(self, match_id):
            if not self.failed:
                self.failed = True
                raise RuntimeError("transient charge lookup failure")
            return real_store.get_match_charge(match_id)

    monkeypatch.setattr(workers, "store", ChargeReadFailure())
    monkeypatch.setattr(workers, "MATCH_API_KEYS", {})
    monkeypatch.setattr(workers, "MATCH_MODES", {})
    monkeypatch.setattr(workers, "MATCH_FLIP", {})
    workers.run_simulation(mid)
    charge = real_store.get_match_charge(mid)
    assert charge["status"] == "settled"
    assert charge["charged_cost"] == 20
    assert real_store.get_credit_balance("u1") == 80


def test_worker_cancellation_race_cannot_leave_running_row(
        store, paid_prices, monkeypatch):
    import workers

    purchase(store)
    info, _ = paid_match(store, key="key-cancel-race", mid="m-cancel-race")
    mid = info["match_id"]
    real_store = store

    class CancelOnRunning:
        def __init__(self):
            self.triggered = False

        def __getattr__(self, name):
            return getattr(real_store, name)

        def set_status(self, match_id, status, error=None):
            if status == "running" and not self.triggered:
                self.triggered = True
                # Commit cancellation after the worker read the queued row,
                # then simulate its old status write winning the race.
                real_store.cancel_match(match_id)
            return real_store.set_status(match_id, status, error)

    monkeypatch.setattr(workers, "store", CancelOnRunning())
    monkeypatch.setattr(workers, "MATCH_API_KEYS", {})
    monkeypatch.setattr(workers, "MATCH_MODES", {})
    monkeypatch.setattr(workers, "MATCH_FLIP", {})
    workers.run_simulation(mid)
    assert real_store.get_match(mid)["status"] == "error"
    assert real_store.get_match(mid)["cancelled"] == 1
    assert real_store.get_match_charge(mid)["status"] == "refunded"
    assert real_store.get_credit_balance("u1") == 100


def test_worker_rebuilds_byok_authorization_after_restart(
        store, paid_prices, monkeypatch):
    import main
    import workers

    mid = store.create_match(
        PAID, "mock:duelist", ["tip"], byok_requested=True)
    monkeypatch.setattr(workers, "store", store)
    monkeypatch.setattr(workers, "MATCH_API_KEYS", {mid: "sk-test-byok-key"})
    monkeypatch.setattr(workers, "MATCH_MODES", {})
    monkeypatch.setattr(workers, "MATCH_FLIP", {})
    captured = {}

    class StopAfterConstruction:
        def __init__(self, *args, **kwargs):
            captured.update(kwargs)
            raise RuntimeError("stop after checking construction context")

    monkeypatch.setattr(main, "Match", StopAfterConstruction)
    workers.run_simulation(mid)
    fighters = captured["billing"]["fighters"]
    paid_context = next(
        context for context in fighters.values()
        if context["selected_model"] == PAID
    )
    assert paid_context["byok"] is True
    assert paid_context["slot_paid"] is False
    assert store.get_match(mid)["status"] == "error"


def test_worker_does_not_rerun_settled_error_match(store, paid_prices, monkeypatch):
    import main
    import workers

    purchase(store)
    info, _ = paid_match(store, key="key-no-rerun", mid="m-no-rerun")
    mid = info["match_id"]
    store.set_status(mid, "error", "previous worker failed")
    store.set_provenance(mid, {"paid_calls_a": 1, "paid_calls_b": 0})
    monkeypatch.setattr(workers, "store", store)
    monkeypatch.setattr(workers, "MATCH_API_KEYS", {})
    monkeypatch.setattr(workers, "MATCH_MODES", {})
    monkeypatch.setattr(workers, "MATCH_FLIP", {})

    def forbidden_match(*args, **kwargs):
        raise AssertionError("settled/error match must not be rerun")

    monkeypatch.setattr(main, "Match", forbidden_match)
    workers.run_simulation(mid)
    assert store.get_match_charge(mid)["status"] == "settled"
    assert store.get_credit_balance("u1") == 80


def test_free_buddy_thread_does_not_hold_paid_slot():
    from brains import OpenRouterBrain, _track_provider_thread, _untrack_provider_thread

    base = {
        "platform_paid": True, "byok": False, "allowed_paid_models": [PAID],
        "selected_model": PAID,
    }
    context = fighter_billing_contexts(
        base, "m", PAID, "mock:duelist", False)["fighters"][1]
    brain = object.__new__(OpenRouterBrain)
    brain.model = FREE
    brain._billing = context
    release = threading.Event()
    thread = threading.Thread(target=release.wait, daemon=True)
    _track_provider_thread(brain, thread)
    thread.start()
    try:
        match = SimpleNamespace(b1=brain, b2=None)
        assert wait_for_match_provider_calls(match, timeout_s=0.01) == set()
        brain.model = PAID
        # A newly started exact selected paid attempt is billable.
        paid_thread = threading.Thread(target=release.wait, daemon=True)
        _track_provider_thread(brain, paid_thread)
        paid_thread.start()
        assert wait_for_match_provider_calls(match, timeout_s=0.01) == {"a"}
        _untrack_provider_thread(brain, paid_thread)
        paid_thread.join(1)
    finally:
        release.set()
        thread.join(1)
        _untrack_provider_thread(brain, thread)


def test_unresolved_provider_thread_conservatively_blocks_refund():
    class Brain:
        pass

    brain = Brain()
    brain._billing = {
        "slot_paid": True, "slot": "a",
        "tracker": {"lock": threading.Lock(), "threads": set()},
    }
    match = SimpleNamespace(b1=brain, b2=None)
    release = threading.Event()
    thread = threading.Thread(target=release.wait, daemon=True)
    brain._billing["tracker"]["threads"].add(thread)
    thread.start()
    try:
        assert wait_for_match_provider_calls(match, timeout_s=0.02) == {"a"}
    finally:
        release.set()
        thread.join(1)
    assert wait_for_match_provider_calls(match, timeout_s=0.02) == set()
