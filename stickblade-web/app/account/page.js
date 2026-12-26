"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import SiteNav, { SiteFooter } from "@/components/SiteNav";
import {
  createCheckout, getBillingPacks, getMe,
} from "@/lib/api";
import {
  authConfigured, onAuthChange, signInWithGoogle, signOut,
} from "@/lib/auth";

function money(minor, currency) {
  try {
    return new Intl.NumberFormat(undefined, {
      style: "currency", currency: (currency || "usd").toUpperCase(),
    }).format((minor || 0) / 100);
  } catch {
    return `${(minor || 0) / 100} ${currency || "usd"}`;
  }
}

export default function AccountPage() {
  const [me, setMe] = useState(null);
  const [packs, setPacks] = useState([]);
  const [billingConfigured, setBillingConfigured] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    const [profile, packData] = await Promise.all([getMe(), getBillingPacks()]);
    setMe(profile);
    setPacks(packData.packs || []);
    setBillingConfigured(Boolean(packData.configured));
  }, []);

  useEffect(() => {
    let active = true;
    load().catch((e) => active && setError(e.message));
    if (typeof window !== "undefined") {
      const result = new URLSearchParams(window.location.search).get("checkout");
      if (result === "success") setNotice("Checkout completed. Your credit balance may take a moment to update.");
      if (result === "cancelled") setNotice("Checkout was cancelled; no credits were added.");
    }
    const unsubscribe = onAuthChange(() => {
      load().catch((e) => active && setError(e.message));
    });
    return () => { active = false; unsubscribe(); };
  }, [load]);

  async function checkout(pack) {
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await createCheckout(pack.id);
      if (!result.url) throw new Error("Checkout did not return a redirect URL.");
      window.location.assign(result.url);
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  }

  async function logout() {
    setBusy(true); setError("");
    try {
      await signOut();
      await load();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <SiteNav />
      <div className="container">
        <section className="tagline">
          <h1>👤 Account &amp; credits</h1>
          <p>Paid models and paid brackets use a verified Google identity. Free and scripted fights remain anonymous.</p>
        </section>

        {!authConfigured && (
          <div className="panel" role="status">
            <b>Google sign-in is not configured.</b>
            <p style={{ color: "var(--dim)" }}>
              Set the public Supabase URL and anon key for this deployment. No service-role key is needed or allowed in the browser.
            </p>
          </div>
        )}
        {error && <div className="panel" role="alert" style={{ borderColor: "var(--red)" }}>{error}</div>}
        {notice && <div className="panel" role="status">{notice}</div>}

        <div className="panel">
          <div className="panel-head"><span className="panel-title"><span className="tick" /> Sign-in</span></div>
          {!me ? (
            <p style={{ color: "var(--dim)" }}>Loading your session…</p>
          ) : me.authenticated ? (
            <div>
              <p><b>{me.user?.email}</b></p>
              <p style={{ color: "var(--gold)", fontSize: 24 }}>{me.credits || 0} credits</p>
              <p style={{ color: "var(--dim)" }}>Paid brackets require enough credits for their maximum quote at admission. Individual fights reserve per fight; unused credits are refunded after settlement.</p>
              <button onClick={logout} disabled={busy}>Sign out</button>
            </div>
          ) : (
            <div>
              <p style={{ color: "var(--dim)" }}>Sign in with a verified Google account to buy credits and start paid fights.</p>
              <button onClick={signInWithGoogle} disabled={!authConfigured || busy}>
                Continue with Google
              </button>
            </div>
          )}
        </div>

        <div className="panel">
          <div className="panel-head"><span className="panel-title gold"><span className="tick" /> Credit packs</span></div>
          {!billingConfigured ? (
            <p style={{ color: "var(--dim)" }}>Credit checkout is not configured yet. Check back after the deployment owner adds packs.</p>
          ) : !me?.authenticated ? (
            <p style={{ color: "var(--dim)" }}>Sign in to purchase credits.</p>
          ) : !packs.length ? (
            <p style={{ color: "var(--dim)" }}>No credit packs are available.</p>
          ) : (
            <div className="row">
              {packs.map((pack) => (
                <div className="panel" key={pack.id} style={{ minWidth: 220 }}>
                  <h3>{pack.name || pack.id}</h3>
                  <p><b>{pack.credits} credits</b></p>
                  <p style={{ color: "var(--gold)" }}>{money(pack.amount_minor, pack.currency)}</p>
                  <button onClick={() => checkout(pack)} disabled={busy || !me?.authenticated}>
                    {busy ? "Opening checkout…" : "Buy credits"}
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        <p><Link href="/" style={{ color: "var(--gold)" }}>← Back to the arena</Link></p>
      </div>
      <SiteFooter />
    </>
  );
}
