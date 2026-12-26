"""Match + tournament workers.

`run_simulation` is the only place a match is actually fought: it builds the
`Match`, streams blind turns into `runtime.LIVE_STATE`, records the replay and
persists the result. `worker_loop` and `tournament_worker_loop` are the two
daemon threads that drain their queues.

Split out of server.py so the HTTP layer is routes-and-validation only. The
threads are deliberately NOT started here — `server` starts them after import,
so importing this module from a test or a tool never spawns a thread.
"""
from __future__ import annotations

import os
import threading
import uuid

import config as C
import billing as billing_service

from runtime import (
    store, jobs, tournament_jobs, MATCH_MODES, MATCH_FLIP, MATCH_API_KEYS,
    BLIND_NAMES, _obs_bump, _obs_error, _obs_latency, _row_get, _safe_err,
    _live_init, _live_set, _live_clear, _live_publish_turn, _live_snapshot,
)


def deadline_seconds_for(weapon: str) -> int:
    """Wall-clock ceiling for a match, read straight from the fingerprinted
    benchmark spec (`match_rules_spec`) — single source of truth so the
    worker and the published spec can never drift apart."""
    from benchmark import match_rules_spec
    ceilings = match_rules_spec()["wall_clock_ceiling_s"]
    return int(ceilings["bow"] if weapon == "bow" else ceilings["melee"])


def _bool_flag(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "t")
    return bool(value)


def _settle_cancelled_match(store, mid, match_row):
    """Finish a cancellation without leaving a queued/running row active.

    The cancellation API normally performs the queued refund itself.  This
    defensive path also handles a cancellation flag racing with the worker's
    initial status update: refund a still-queued hold, then persist the error
    state before usage-based settlement.
    """
    try:
        current = store.get_match(mid) or match_row
    except Exception:
        current = match_row
    status = current.get("status")
    if status == "queued":
        try:
            store.settle_match_charge(mid, 0)
        except Exception as exc:
            print(f"[billing] queued cancellation refund failed for {mid}: "
                  f"{_safe_err(exc)}")
    if status in ("queued", "running"):
        try:
            store.set_status(mid, "error", "cancelled by user")
            current = store.get_match(mid) or current
        except Exception as exc:
            print(f"[billing] cancellation status failed for {mid}: {_safe_err(exc)}")
    billing_service.finalize_match(store, mid, current, None, None)


def _rollback_unplayed_turn(match) -> None:
    """Roll the turn counter back to the last stamped turn.

    `_start_thinking` increments `match.turn` before the LLMs answer, but
    `_record_turn` only runs at `_begin_sim`. A wall-clock cutoff landing
    mid-think therefore leaves turn N counted while action_log holds N-1
    entries — replay meta, the DB row and the action log disagree and the
    replay-integrity `action_log_complete` check fails. Roll the counter
    back so a cut match reports exactly the turns it actually played.
    """
    if match.turn > len(match.action_log):
        match.turn = len(match.action_log)


def run_simulation(mid):
    """Worker: run one headless match and store the replay (names hidden)."""
    import time as _t
    import pygame
    from main import Match
    from recorder import ReplayRecorder, RecordingFX

    m = store.get_match(mid)
    match = None
    # Provenance is built on the normal completion path.  Keep it initialized
    # so an exception during brain construction/first turn still reaches the
    # billing finally block without an unbound-local failure.
    prov = None
    charge = None
    if m is None:
        # No brain was constructed, so no provider call can have occurred.
        billing_service.finalize_match(store, mid, None, None, None)
        raise RuntimeError(f"match row {mid} not found in storage")
    try:
        if callable(getattr(store, "get_match_charge", None)):
            charge = store.get_match_charge(mid)
        # Finished and errored rows are never executed a second time.  In
        # particular, a retry must not make new provider calls after a charge
        # was already settled or after a worker already recorded an error.
        if m.get("status") == "done":
            billing_service.finalize_match(store, mid, m, None, None)
            return
        if m.get("status") == "error":
            billing_service.finalize_match(store, mid, m, None, None)
            return
        if m.get("status") not in ("queued", "running"):
            billing_service.finalize_match(store, mid, m, None, None)
            return
        if charge and charge.get("status") not in (None, "reserved"):
            store.set_status(
                mid, "error", "match billing already settled; refusing to rerun")
            billing_service.finalize_match(store, mid, m, None, None)
            return

        mm = MATCH_MODES.get(mid, {})
        in_memory_billing = mm.get("billing") or {}
        charge_byok = _bool_flag((charge or {}).get("byok"))
        billing_byok = charge_byok or _bool_flag(in_memory_billing.get("byok"))
        platform_paid = bool(
            (charge and int(charge.get("reserved_cost") or 0) > 0)
            or in_memory_billing.get("platform_paid"))
        if platform_paid and not charge:
            raise billing_service.BillingError(
                "paid match has no durable credit reservation", 409,
                "missing_credit_reservation")

        # A BYOK-only paid match has no match_charges row.  The durable flag
        # is therefore checked in addition to the in-memory quote.  Never
        # silently substitute the server's OpenRouter key after a restart.
        needs_byok_key = False
        if billing_byok or _bool_flag(m.get("byok_requested")):
            from model_access import access_for, byok_eligible
            for model_id in (m.get("model_a"), m.get("model_b")):
                try:
                    paid = access_for(model_id).get("tier") == "paid"
                except Exception:
                    paid = True  # malformed policy fails closed
                if paid and byok_eligible(model_id):
                    needs_byok_key = True
                    break
        if needs_byok_key and not MATCH_API_KEYS.get(mid):
            # No provider brain has been constructed on this attempt.  Queued
            # rows can be refunded explicitly; running rows without a usage
            # marker fail closed in finalize_match.
            if m.get("status") == "queued":
                billing_service.finalize_match(
                    store, mid, m, None,
                    {"paid_calls_a": 0, "paid_calls_b": 0})
            else:
                billing_service.finalize_match(store, mid, m, None, None)
            store.set_status(
                mid, "error", "BYOK key unavailable; match was not resumed")
            return
        if m.get("status") == "running":
            # A second invocation is a retry, not a new fight.  Reconcile the
            # durable usage and stop rather than spending the reservation on a
            # duplicate provider ladder.
            billing_service.finalize_match(store, mid, m, None, None)
            store.set_status(
                mid, "error", "interrupted match was not resumed")
            return

        # Re-check immediately before the state transition.  A cancellation
        # committed after the initial row read must win over this update.
        try:
            cancelled_now = store.is_cancelled(mid)
        except Exception:
            cancelled_now = False
        if cancelled_now:
            _settle_cancelled_match(store, mid, m)
            return
        store.set_status(mid, "running")
        _live_init(mid)      # wait-screen listeners start seeing turn/quip updates
        _live_set(mid, queue_pos=0)  # by definition — we just dequeued this one
        try:
            cancelled_now = store.is_cancelled(mid)
        except Exception:
            # The normal polling loop below handles transient cancel-store
            # failures; do not turn one into a provider call or a charge.
            cancelled_now = False
        if cancelled_now:
            _settle_cancelled_match(store, mid, m)
            return
        if not pygame.get_init():
            pygame.init()
            pygame.display.set_mode((C.WIDTH, C.HEIGHT))
        sharp = m["sharp"].split(",")
        rec = ReplayRecorder(every=2)
        fx = RecordingFX(rec)

        # Random A↔green/B↔blue assignment for true blind voting. If the
        # caller didn't pre-pick (legacy match rows), pick now.
        import random as _r
        flip = MATCH_FLIP.pop(mid, None)
        if flip is None:
            flip = _r.random() < 0.5
        # Persist so the worker, reveal endpoint and replay all agree.
        store.set_flip(mid, flip)

        # If flipped, swap which model the engine assigns to fighter1 vs fighter2
        # (fighter1 is rendered GREEN on the left, fighter2 BLUE on the right).
        if flip:
            slot_left, slot_right = m["model_b"], m["model_a"]
        else:
            slot_left, slot_right = m["model_a"], m["model_b"]
        # BYOK: consume the per-match key (if any) and pass into Match.
        # Popping here (not in finally) means we never re-read the key
        # even if the sim somehow got restarted for the same mid.
        byok = MATCH_API_KEYS.pop(mid, None)
        mode = mm.get("mode") or m.get("mode") or "macro"
        weapon = mm.get("weapon") or m.get("weapon") or "sword"
        arena = mm.get("arena") or m.get("arena") or "normal"
        blindfolded = mm.get("blindfolded") if "blindfolded" in mm else m.get("blindfolded", False)
        # ---- benchmark spec v1.0 knobs (recorded at request time) ----
        seed = mm.get("seed", None)
        if seed is None:
            seed = _row_get(m, "seed")
        match_length = mm.get("match_length") or _row_get(m, "match_length") or "full"
        fallback_policy = (mm.get("fallback_policy")
                           or _row_get(m, "fallback_policy") or "strict")

        # Recreate the non-secret authorization context after a restart from
        # the private charge row.  The in-memory dict is preferred when it
        # has the original request quote; the durable row is authoritative
        # for costs and the paid-model allowlist.
        base_billing = dict(mm.get("billing") or {})
        if charge:
            allowed = charge.get("allowed_paid_models") or []
            if isinstance(allowed, str):
                import json as _json
                try:
                    allowed = _json.loads(allowed)
                except (TypeError, ValueError):
                    allowed = []
            byok_value = charge.get("byok", False)
            if isinstance(byok_value, str):
                byok_value = byok_value.lower() in ("1", "true", "yes")
            base_billing = {
                **base_billing,
                "platform_paid": int(charge.get("reserved_cost") or 0) > 0,
                "allowed_paid_models": list(allowed),
                "byok": bool(byok_value),
                "cost_a": int(charge.get("cost_a") or 0),
                "cost_b": int(charge.get("cost_b") or 0),
                "reserved_cost": int(charge.get("reserved_cost") or 0),
                "model_a": charge.get("model_a") or m.get("model_a"),
                "model_b": charge.get("model_b") or m.get("model_b"),
                "tournament_id": charge.get("tournament_id"),
            }
        # A BYOK-only match has no match_charges row.  If this is a restart
        # with the key restored by an embedding process but MATCH_MODES was
        # lost, rebuild the non-secret authorization context from the durable
        # request instead of constructing an unscoped brain.  A mixed match
        # that still needs platform credits must have a durable reservation.
        if not base_billing and _bool_flag(m.get("byok_requested")):
            from model_access import quote_for_models
            durable_quote = quote_for_models(
                m["model_a"], m["model_b"], byok=True)
            if durable_quote["platform_paid"]:
                raise billing_service.BillingError(
                    "paid match has no durable credit reservation", 409,
                    "missing_credit_reservation")
            durable_costs = {
                slot["slot"]: slot["credits"]
                for slot in durable_quote["paid_slots"]
            }
            base_billing = {
                "platform_paid": False,
                "allowed_paid_models": durable_quote["allowed_paid_models"],
                "byok": True,
                "model_a": m["model_a"], "model_b": m["model_b"],
                "cost_a": durable_costs.get("a", 0),
                "cost_b": durable_costs.get("b", 0),
                "reserved_cost": 0,
            }
        fighter_billing = None
        if base_billing:
            base_billing.setdefault("model_a", m.get("model_a"))
            base_billing.setdefault("model_b", m.get("model_b"))
            fighter_billing = billing_service.fighter_billing_contexts(
                base_billing, mid, m["model_a"], m["model_b"], flip)
        match = Match(slot_left, slot_right, sharp, fx,
                      log_path=os.path.join(store.root, f"log_{mid}.json"),
                      mode=mode,
                      weapon=weapon,
                      arena=arena,
                      blindfolded=blindfolded,
                      api_key=byok,
                      seed=seed,
                      match_length=match_length,
                      fallback_policy=fallback_policy,
                      billing=fighter_billing)
        # blind mode: hide model identity in the replay itself
        if m["blind"]:
            match.f1.name = match.b1.label = BLIND_NAMES["a"]
            match.f2.name = match.b2.label = BLIND_NAMES["b"]
        rec.attach(match)

        # ---------- pre-fight trash talk -----------------------------------
        # Each brain gets to throw one line at the OTHER model's display name.
        # Mocks return canned lines instantly; real models go through
        # chat_with_timeout (≤15s budget). Captured server-side, in canvas
        # coordinates, so the blind/flip stays consistent.
        try:
            from brains import pre_fight_quip
            name_left  = "Fighter A" if m["blind"] else C.ARENA_MODELS.get(slot_left, slot_left)
            name_right = "Fighter B" if m["blind"] else C.ARENA_MODELS.get(slot_right, slot_right)
            quip_a = pre_fight_quip(match.b1, name_right, weapon=weapon)
            quip_b = pre_fight_quip(match.b2, name_left,  weapon=weapon)
            rec.set_quips(quip_a, quip_b)
            # Publish to the wait-screen the instant they're ready — these
            # generate BEFORE the physics loop starts, so users see the
            # trash-talk within ~5-15s instead of waiting the full 30-90s
            # for the replay JSON. Canvas-side keys (a/b), no model names.
            _live_set(mid, quips=None if m["blind"] else {"a": quip_a, "b": quip_b})
        except Exception as e:
            print(f"[quip] failed: {e}")
        # Budget SIM frames only — LLM thinking time must not eat the match.
        # Hard wall-clock ceiling protects against a hung brain. The value
        # comes from the fingerprinted benchmark spec: spec v1.3 set 300 s
        # for every weapon (melee was 180 s through spec 1.2, which cut
        # full 24-turn melees mid-match once both sides were real LLMs —
        # e.g. replay 86e85e068a73, cut at turn 20/24). Bow already had
        # 300 s: it is structurally slower (kite range, arrows miss more,
        # gravity + wind → more turns before a hit lands; a 5-turn bow hit
        # the old 3-min cap at 74 vs 59 HP — replay 1d0a73faf1d6,
        # 2026-07-28). The ceiling still bounds each match for queue-DoS
        # purposes; MAX_QUEUE and the per-IP rate limits do the rest.
        # Was flat 3*60 (leftover debug value was 45*60, fixed in 561a8ba).
        deadline_seconds = deadline_seconds_for(match.weapon)
        deadline = _t.time() + deadline_seconds
        sim_frames = 0
        # Live wait-screen ticker: publish each turn to LIVE_STATE the moment
        # it finalizes (hits appended). Rule: match.log[i] is finalized once
        # match.log has grown past i (i.e. the NEXT turn started) OR the
        # match is over. Watching len() avoids racing with the PH_SIM ->
        # PH_THINK phase transition.
        last_published = 0
        _live_set(mid, total_turns=match.max_turns,
                  match_length=match.match_length,
                  seed=match.seed, started_at=_t.time())
        def _publish_finalized():
            nonlocal last_published
            # Everything before the last entry is guaranteed finalized.
            target = len(match.log) - 1
            if match.phase == Match.PH_OVER:
                target = len(match.log)   # include the very last entry too
            while last_published < target:
                _live_publish_turn(mid, match.log[last_published],
                                   match.f1, match.f2, flip)
                last_published += 1
        last_phase = None
        last_cancel_poll = 0.0
        def _is_cancelled():
            nonlocal last_cancel_poll
            snap = _live_snapshot(mid)
            if snap and snap.get("cancelled"):
                return True
            now = _t.time()
            if now - last_cancel_poll >= 1.0:
                last_cancel_poll = now
                try:
                    if store.is_cancelled(mid):
                        _live_set(mid, cancelled=True)
                        return True
                except Exception as e:
                    print(f"[worker] cancel poll failed for {mid}: {e}")
            return False
        sim_frame_limit = 60 * 60 * 10
        while match.phase != Match.PH_OVER and _t.time() < deadline \
                and sim_frames < sim_frame_limit:
            # User-initiated cancel (action-plan §13). Fast-path checks
            # in-memory LIVE_STATE every frame; DB is polled at most once
            # per second to avoid ~60 req/s against Supabase per match.
            if _is_cancelled():
                store.set_status(mid, "error", "cancelled by user")
                _obs_bump("matches_cancelled")
                _live_set(mid, cancelled=True)
                return
            match.update(1 / 60, False)
            fx.update(1 / 60)
            rec.tick()
            _publish_finalized()
            if match.phase != last_phase:
                # Progress-timeline signal for the wait screen: THINKING =
                # "models are deciding", SIM = "physics resolving". Cheap
                # (only writes on transition) and it's the difference between
                # a progress bar the user trusts and a spinner they don't.
                last_phase = match.phase
                _live_set(mid, phase=match.phase)
            if match.phase == Match.PH_THINK:
                # Publish what the user is actually waiting for: "prompting
                # the models", not a fake progress bar (action-plan §13).
                _live_set(mid, phase="prompting",
                          thinking_s=round(_t.time() - match._turn_started_at["1"], 1))
                _t.sleep(0.02)      # don't burn CPU while LLMs think
            else:
                _live_set(mid, phase="simulating")
                sim_frames += 1
        wall_clock_ceiling_hit = (
            match.phase != Match.PH_OVER
            and match.result is None
            and _t.time() >= deadline
        )
        sim_frame_limit_hit = (
            match.phase != Match.PH_OVER
            and match.result is None
            and not wall_clock_ceiling_hit
            and sim_frames >= sim_frame_limit
        )
        cutoff_reason = (
            "wall_clock_ceiling" if wall_clock_ceiling_hit
            else "sim_frame_limit" if sim_frame_limit_hit
            else None
        )
        if cutoff_reason:
            _live_set(mid, cutoff_reason=cutoff_reason,
                      wall_clock_ceiling_s=deadline_seconds)
        _publish_finalized()   # flush the final turn(s)
        if match.result is None:    # timeout/ceiling hit mid-match:
            # A cutoff can land while a turn is still thinking: roll the
            # counter back to the last stamped turn, finish on points from
            # current HP, and do it BEFORE the tail frames — the terminal
            # frame must be recorded after PH_OVER so the replay ends with
            # over=1 (integrity `result_consistent`).
            _rollback_unplayed_turn(match)
            match._finish()         # decide on points from current HP
        for _ in range(90):
            match.update(1 / 60, False)
            fx.update(1 / 60)
            rec.tick()
        res = match.result
        if res["winner"] is None:
            side = "draw"
        else:
            side = "a" if res["winner"] == match.f1.name else "b"

        # ---------- post-fight commentary / roast --------------------------
        # We use whichever brain is more available (winner's by default). The
        # commentator gets the REAL model names; the public reveal only shows
        # it after the voter has cast their vote (handled by /api/vote/{id}).
        commentary = ""
        try:
            from brains import commentator_roast
            wname_real = (C.ARENA_MODELS.get(slot_left, slot_left)
                          if side == "a" else
                          C.ARENA_MODELS.get(slot_right, slot_right))
            lname_real = (C.ARENA_MODELS.get(slot_right, slot_right)
                          if side == "a" else
                          C.ARENA_MODELS.get(slot_left, slot_left))
            if side == "draw":
                wname_real = "Fighter A"; lname_real = "Fighter B"
            # Commentator = the WINNING brain (loser roasting themselves reads weird).
            commentator = match.b1 if side == "a" else match.b2
            commentary = commentator_roast(
                commentator, wname_real, lname_real, res["method"],
                res["turns"], match.weapon, sharp,
                final_hp=res.get("final_hp", {}))
        except Exception as e:
            print(f"[commentary] failed: {e}")

        replay = rec.build()
        prov = match.build_provenance()
        if cutoff_reason:
            meta = replay.setdefault("meta", {})
            meta["cutoff_reason"] = cutoff_reason
            meta["wall_clock_ceiling_hit"] = wall_clock_ceiling_hit
            meta["wall_clock_ceiling_s"] = deadline_seconds
            prov["cutoff_reason"] = cutoff_reason
            prov["wall_clock_ceiling_hit"] = wall_clock_ceiling_hit
            prov["wall_clock_ceiling_s"] = deadline_seconds
            if isinstance(meta.get("provenance"), dict):
                meta["provenance"].update({
                    "cutoff_reason": cutoff_reason,
                    "wall_clock_ceiling_hit": wall_clock_ceiling_hit,
                    "wall_clock_ceiling_s": deadline_seconds,
                })
        if _is_cancelled():
            _obs_bump("matches_cancelled")
            _live_set(mid, cancelled=True)
            return
        finished = store.finish_match(mid, side, res["method"], res["turns"],
                                      replay, commentary=commentary, provenance=prov)
        if finished is False:
            _obs_bump("matches_cancelled")
            _live_set(mid, cancelled=True)
            return
        _obs_bump("matches_done")
        _obs_latency([prov.get("latency_ms_a"), prov.get("latency_ms_b")])
        if prov.get("fallback_used"):
            _obs_bump("matches_with_fallback")
    except Exception as e:
        import traceback
        traceback.print_exc()
        _obs_bump("matches_error")
        _obs_error(e, "run_simulation")
        if match is None and m.get("status") == "queued":
            # A queued row has not started a provider ladder, and Match's brain
            # constructors do not make provider requests.  Record an explicit
            # zero so a constructor/setup failure refunds the hold.  A running
            # or error row may already contain usage from an earlier attempt;
            # if setup/charge lookup failed, leave provenance unknown so the
            # settlement path consumes the hold rather than inventing a refund.
            prov = {"paid_calls_a": 0, "paid_calls_b": 0}
        else:
            prov = None
        store.set_status(mid, "error", _safe_err(e))
    finally:
        # Settle exactly once from actual authorized paid calls.  This runs on
        # success, provider error, cancellation and construction failure;
        # unused reservations are refunded rather than becoming a free fight.
        try:
            try:
                current = store.get_match(mid) or m
            except Exception:
                current = m
            if match is not None:
                if prov is None:
                    try:
                        prov = match.build_provenance()
                    except Exception:
                        prov = None
                if prov is not None and current.get("status") != "done":
                    # Persist usage before settlement, including error paths.
                    # The marker lets a later process distinguish a real zero
                    # from a crash before provenance was written.
                    try:
                        store.set_provenance(mid, prov)
                        current = store.get_match(mid) or current
                    except Exception as provenance_error:
                        print(f"[billing] provenance persistence failed for {mid}: "
                              f"{_safe_err(provenance_error)}")
            if m.get("status") != "done" or match is not None:
                billing_service.finalize_match(
                    store, mid, current, match, prov)
        except Exception as billing_error:
            # Never hide the original simulation outcome, but make a billing
            # failure visible to the operator instead of silently stranding
            # credits in 'reserved'.
            print(f"[billing] settlement failed for {mid}: {_safe_err(billing_error)}")
        # Free the per-match config dict now that the sim is done. Without
        # this, MATCH_MODES grew unbounded for the life of the process
        # (~300 bytes/match, small but real on a long-running instance).
        # MATCH_FLIP already pops itself on line 139 above; this closes
        # the matching leak on the mode/weapon/arena side.
        MATCH_MODES.pop(mid, None)
        # Defensive: normally MATCH_API_KEYS[mid] is popped BEFORE Match()
        # is constructed. If an exception fired between the request handler
        # stashing the key and the worker consuming it, the entry would
        # linger — this keeps the map bounded regardless of failure path.
        MATCH_API_KEYS.pop(mid, None)
        # Give clients a beat to fetch the final tick before the state
        # disappears (their poll is every 1.5s; a 3s window covers it).
        # Then wipe LIVE_STATE so long-running processes don't accumulate.
        def _delayed_clear(_mid=mid):
            _t.sleep(3.0)
            _live_clear(_mid)
        threading.Thread(target=_delayed_clear, daemon=True).start()


def worker_loop():
    while True:
        mid = jobs.get()
        try:
            run_simulation(mid)
        except Exception as e:          # never let the worker die
            import traceback
            traceback.print_exc()
            try:
                store.set_status(mid, "error", _safe_err(e))
            except Exception:
                pass


# ===========================================================================
# Tournaments — single-elim brackets of 4 or 8 models.
# Each round runs every match SYNCHRONOUSLY through run_simulation so the
# bracket state machine is dead simple. Tournaments live in their own queue
# / worker so they don't starve the single-match queue.
# ===========================================================================


def _adjust_round_seeding(round_models):
    """Standard tournament bracket order so 1 vs N, 2 vs N-1, etc.
    For an 8-tournament: [s1,s2,s3,s4,s5,s6,s7,s8] -> [s1,s8,s4,s5,s3,s6,s2,s7].
    For a 4-tournament:  [s1,s2,s3,s4]            -> [s1,s4,s2,s3]."""
    n = len(round_models)
    if n == 8:
        order = [0, 7, 3, 4, 2, 5, 1, 6]
    elif n == 4:
        order = [0, 3, 1, 2]
    else:                                         # arbitrary even N
        order = []
        for i in range(n // 2):
            order += [i, n - 1 - i]
    return [round_models[i] for i in order]


def _run_one_tournament_match(t, round_n, slot, model_a, model_b):
    """Queue a single tournament fight via the normal storage/sim path,
    wait for it, then return the WINNER MODEL ID (or model_a on draw — by
    seed order)."""
    sharp = t["sharp"].split(",") if isinstance(t["sharp"], str) else list(t["sharp"])
    weapon = t.get("weapon") or "sword"
    t_mode = t.get("mode", "macro")
    t_arena = t.get("arena", "normal")
    tournament_billing = None
    if callable(getattr(store, "get_tournament_billing", None)):
        tournament_billing = store.get_tournament_billing(t["id"])
    context = None
    mid = None
    if tournament_billing:
        quote = tournament_billing.get("quote") or {}
        user = {"id": tournament_billing["user_id"],
                "email": tournament_billing.get("email"),
                "email_verified": bool(tournament_billing.get("email_verified"))}
        # Quote the actual pair again.  Never trust a price or paid roster
        # supplied by the worker/browser; only the admission quote authorizes
        # models, and the storage transaction reserves the exact fight cost.
        from model_access import quote_for_models
        fight_quote = quote_for_models(model_a, model_b, byok=False)
        if fight_quote["platform_paid"]:
            # A bracket position has one stable fight identity.  If a worker
            # retries after an ambiguous database/worker failure, the storage
            # idempotency key returns this same match instead of charging a
            # second hold for the same round and slot.
            mid = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"stickblade:tournament:{t['id']}:{round_n}:{slot}",
            ).hex[:12]
            context = billing_service.tournament_match_billing(
                quote, user, model_a, model_b, t["id"], mid, round_n, slot)
            info = store.create_match(
                model_a, model_b, sharp, blind=False, weapon=weapon,
                mode=t_mode, arena=t_arena, match_id=mid,
                billing=context, return_info=True)
            mid = info["match_id"]
        else:
            # A later free-vs-free fight needs no credit hold, but still gets
            # an authorization context so no paid buddy can appear silently.
            mid = store.create_match(model_a, model_b, sharp, blind=False,
                                     weapon=weapon, mode=t_mode, arena=t_arena)
            context = {
                "platform_paid": False, "allowed_paid_models": [],
                "byok": False, "model_a": model_a, "model_b": model_b,
                "cost_a": 0, "cost_b": 0, "reserved_cost": 0,
                "tournament_id": t["id"],
            }
    else:
        # Legacy/free brackets remain anonymous and use the original path.
        mid = store.create_match(model_a, model_b, sharp, blind=False,
                                 weapon=weapon, mode=t_mode, arena=t_arena)
    # Same arena / mode for the whole tournament — MATCH_MODES is the
    # in-memory routing dict for the sim worker; the persistent match
    # row now also carries mode/arena for correct elo cell attribution.
    MATCH_MODES[mid] = {"mode": t_mode, "weapon": weapon, "arena": t_arena,
                        "billing": context or {
                            "platform_paid": False, "allowed_paid_models": [],
                            "byok": False, "model_a": model_a, "model_b": model_b,
                            "cost_a": 0, "cost_b": 0, "reserved_cost": 0,
                        }}
    # Tournaments are not user-voted, so we always use flip=False — the
    # bracket viewer cares about model identity, not blind canvas slots.
    MATCH_FLIP[mid] = False
    store.bind_tournament_match(t["id"], round_n, slot, mid)
    # Run the simulation INLINE in this worker thread (not via the single-
    # match queue) so we don't deadlock if the queue is busy.
    run_simulation(mid)
    m = store.get_match(mid)
    if m is None:
        raise RuntimeError(f"tournament match {mid} disappeared")
    if m["status"] != "done":
        if tournament_billing:
            # Do not keep spending later-round reservations after a paid fight
            # fails.  run_tournament will abort and refund unplayed holds.
            raise RuntimeError(f"paid tournament fight {mid} failed")
        # Preserve the historical anonymous/scripted bracket behavior:
        # seed-1 (higher seed) advances by default on error / timeout.
        return model_a
    winner_side = m["winner_side"]
    if winner_side == "a":  return model_a
    if winner_side == "b":  return model_b
    return model_a   # draw → higher seed advances


def run_tournament(tid):
    """Play out a single-elim bracket. Updates progress after every match."""
    t = store.get_tournament(tid)
    if not t:
        return
    try:
        store.set_tournament_status(tid, "running")
        round_models = _adjust_round_seeding(t["models"])
        round_n = 1
        max_rounds = (t["size"]).bit_length() - 1  # 4 -> 2, 8 -> 3

        # Seed all R1 matches into the bracket table up-front so the UI can
        # render the empty bracket immediately.
        for slot in range(len(round_models) // 2):
            a = round_models[slot * 2]
            b = round_models[slot * 2 + 1]
            store.add_tournament_match(tid, round_n, slot, a, b)
        store.set_tournament_round(tid, round_n)

        while round_n <= max_rounds:
            winners = []
            for slot in range(len(round_models) // 2):
                a = round_models[slot * 2]
                b = round_models[slot * 2 + 1]
                print(f"[tournament {tid}] R{round_n} slot {slot}: {a} vs {b}")
                w = _run_one_tournament_match(t, round_n, slot, a, b)
                store.set_tournament_match_winner(tid, round_n, slot, w)
                winners.append(w)
            round_n += 1
            round_models = winners
            if round_n <= max_rounds:
                store.set_tournament_round(tid, round_n)
                # Seed the next round's pending matches into the table.
                for slot in range(len(round_models) // 2):
                    a = round_models[slot * 2]
                    b = round_models[slot * 2 + 1]
                    store.add_tournament_match(tid, round_n, slot, a, b)
        # round_models now has 1 entry — the champion
        champion = round_models[0]
        store.finish_tournament(tid, champion)
        print(f"[tournament {tid}] CHAMPION: {champion}")
    except Exception as e:
        import traceback
        traceback.print_exc()
        # Refund any queued/unplayed fight reservations before marking the
        # bracket failed.  Already-settled fights keep their actual charge.
        try:
            if callable(getattr(store, "abort_tournament_billing", None)):
                store.abort_tournament_billing(tid)
        except Exception as billing_error:
            print(f"[billing] tournament cleanup failed for {tid}: {_safe_err(billing_error)}")
        store.set_tournament_status(tid, "error", _safe_err(e))


def tournament_worker_loop():
    while True:
        tid = tournament_jobs.get()
        try:
            run_tournament(tid)
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                store.set_tournament_status(tid, "error", _safe_err(e))
            except Exception:
                pass
