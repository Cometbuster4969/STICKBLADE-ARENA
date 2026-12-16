/**
 * Accessibility + display preferences.
 *
 * Persisted in localStorage and applied as `data-*` attributes on <html>,
 * so plain CSS can react without any runtime cost:
 *
 *   data-motion="reduced"  → kill animations, transitions, ticker scroll
 *   data-contrast="high"   → stronger borders/text, no low-contrast dim text
 *   data-fx="off"          → no screen shake / flash / particles in the canvas
 *
 * Reduced motion is also auto-detected from the OS setting
 * (prefers-reduced-motion) the first time a visitor lands — we only store
 * an explicit value once the user actively overrides it (§15).
 */
export const MOTION_KEY = "sba.a11y.motion";
export const CONTRAST_KEY = "sba.a11y.contrast";
export const FX_KEY = "sba.a11y.fx";

function read(key, fallback = null) {
  if (typeof window === "undefined") return fallback;
  try {
    return localStorage.getItem(key);
  } catch {
    return fallback;
  }
}

function write(key, value) {
  if (typeof window === "undefined") return;
  try {
    if (value == null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    /* private mode — preference just won't persist */
  }
}

export function readPrefs() {
  if (typeof window === "undefined") {
    return { motion: "full", contrast: "normal", fx: "on" };
  }
  const storedMotion = read(MOTION_KEY);
  let motion = storedMotion;
  if (!motion) {
    // Respect the OS setting until the user states a preference.
    motion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
      ? "reduced"
      : "full";
  }
  return {
    motion,
    contrast: read(CONTRAST_KEY) || "normal",
    fx: read(FX_KEY) || "on",
  };
}

export function applyPrefs(prefs) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.dataset.motion = prefs.motion === "reduced" ? "reduced" : "full";
  root.dataset.contrast = prefs.contrast === "high" ? "high" : "normal";
  root.dataset.fx = prefs.fx === "off" ? "off" : "on";
}

export function savePref(patch) {
  const current = readPrefs();
  const next = { ...current, ...patch };
  if (patch.motion != null) write(MOTION_KEY, patch.motion);
  if (patch.contrast != null) write(CONTRAST_KEY, patch.contrast);
  if (patch.fx != null) write(FX_KEY, patch.fx);
  applyPrefs(next);
  return next;
}


// ---------------------------------------------------------------- §6 tier
// Self-declared evaluator tier, persisted so returning evaluators are not
// asked on every single vote. This is a LABEL on the vote, not a weight —
// see components/VotePanel.js.
export const TIER_KEY = "sba.voter.tier";

export function getVoterTier() {
  const v = read(TIER_KEY);
  return v === "expert" ? "expert" : "casual";
}

export function setVoterTier(tier) {
  write(TIER_KEY, tier === "expert" ? "expert" : "casual");
}


// ------------------------------------------------------- predict streak
// Canonical storage key shared by / and /replay. Reads legacy formats
// (`sba.predictStreak` scalar + `sba.predictBest`/`Wins`/`Total` OR
// `sb.predictStreak.v1` JSON) so existing users don't lose history.
export const PREDICT_STREAK_KEY = "sb.predictStreak.v1";
const LEGACY_STREAK_KEYS = {
  cur: "sba.predictStreak",
  best: "sba.predictBest",
  wins: "sba.predictWins",
  total: "sba.predictTotal",
};
const EMPTY_STREAK = { cur: 0, best: 0, wins: 0, total: 0 };

export function readPredictStreak() {
  if (typeof window === "undefined") return { ...EMPTY_STREAK };
  const raw = read(PREDICT_STREAK_KEY);
  if (raw) {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        return {
          cur: Number(parsed.cur) || 0,
          best: Number(parsed.best) || 0,
          wins: Number(parsed.wins) || 0,
          total: Number(parsed.total) || 0,
        };
      }
    } catch { /* fall through to legacy keys */ }
  }
  const cur = parseInt(read(LEGACY_STREAK_KEYS.cur) || "0", 10) || 0;
  const best = parseInt(read(LEGACY_STREAK_KEYS.best) || "0", 10) || 0;
  const wins = parseInt(read(LEGACY_STREAK_KEYS.wins) || "0", 10) || 0;
  const total = parseInt(read(LEGACY_STREAK_KEYS.total) || "0", 10) || 0;
  return { cur, best, wins, total };
}

export function writePredictStreak(streak) {
  const next = {
    cur: Number(streak?.cur) || 0,
    best: Number(streak?.best) || 0,
    wins: Number(streak?.wins) || 0,
    total: Number(streak?.total) || 0,
  };
  write(PREDICT_STREAK_KEY, JSON.stringify(next));
  return next;
}
