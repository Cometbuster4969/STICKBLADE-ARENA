/**
 * Model display-name helper.
 *
 * The backend already resolves ids to friendly names in most responses
 * (`/api/models` returns `{id, name}`, `/api/leaderboard` rows carry
 * `r.name`, `/api/recent` and `/api/vote` bake names in server-side).
 * This module is the LAST-LINE fallback for any place we accidentally
 * render a raw id — e.g. a custom user-typed OpenRouter model that
 * isn't in ARENA_MODELS. Prefer server-provided names when available;
 * only reach for `displayName(id)` when you don't have one.
 *
 * Map is kept in sync with stickblade/config.py's ARENA_MODELS.
 * When adding a new model to the backend, also add it here.
 */
export const DISPLAY_NAMES = {
  // OpenRouter :free tier — resynced against the live free catalog
  // 2026-12-14 (12 :free entries). Kept in sync with backend config.py
  // ARENA_MODELS. When OpenRouter rotates a slug off :free (they do
  // this every few weeks on flagship models), REMOVE the entry here +
  // in config.py rather than leave it as a dead link — every 404'd
  // request costs users ~20s of retry-ladder time before falling to
  // a buddy model. Removed this pass (all 404 "unavailable for free"):
  // openai/gpt-oss-20b:free, nvidia/nemotron-3-super-120b-a12b:free,
  // nvidia/nemotron-3-nano-30b-a3b:free, nvidia/nemotron-nano-9b-v2:free,
  // cohere/north-mini-code:free, poolside/laguna-xs-2.1:free.
  // OpenAI
  "openai/gpt-4o-mini":                           "GPT-4o mini",
  // Google
  "google/gemma-4-31b-it:free":                   "Gemma 4 31B",
  "google/gemma-4-26b-a4b-it:free":               "Gemma 4 26B A4B",
  // NVIDIA
  "nvidia/nemotron-3-ultra-550b-a55b:free":       "Nemotron 3 Ultra 550B",
  "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free": "Nemotron 3 Nano Omni Reasoning",
  "nvidia/nemotron-3.5-lightning:free":           "Nemotron 3.5 Lightning",
  // Others
  "openrouter/free":                              "OpenRouter Auto-Router",
  // Groq (kept in sync with stickblade/config.py ARENA_MODELS)
  "groq:llama-3.3-70b-versatile":                 "Llama 3.3 70B (Groq)",
  "groq:llama-3.1-8b-instant":                    "Llama 3.1 8B (Groq, fast)",
  "groq:openai/gpt-oss-120b":                     "GPT-OSS 120B (Groq)",
  "groq:openai/gpt-oss-20b":                      "GPT-OSS 20B (Groq)",
  "groq:deepseek-r1-distill-llama-70b":           "DeepSeek R1 Distill 70B (Groq)",
  "groq:moonshotai/kimi-k2-instruct":             "Kimi K2 (Groq)",
  // No-API mocks
  "mock:duelist":                                 "Mock Duelist (no API)",
  "mock:berserker":                               "Mock Berserker (no API)",
  "bot:random":                                   "🎲 Random Bot (baseline)",
  "bot:greedy":                                   "⚡ Greedy Attacker (baseline)",
  "bot:distance":                                 "📏 Distance Bot (baseline)",
  "bot:pro":                                      "🏆 Scripted Pro (baseline)",
};

/**
 * Best-effort display name for a model id. Returns the id itself if
 * we don't recognize it — that's fine for BYOK / custom-typed ids
 * where the user knows what they entered anyway.
 */
export function displayName(id) {
  if (!id) return "";
  return DISPLAY_NAMES[id] || id;
}

/**
 * Normalize one /api/models row so the UI never renders `undefined`.
 *
 * Fresh backends send the full _model_meta() payload (provider, tier,
 * est_turn_s, reasoning, no_api, modes, cooldown_s). Older deployed
 * backends send only {id, name} — which used to surface as "up to
 * undefineds per turn" plus a wrong "paid" badge on every model.
 *
 * Every field except est_turn_s is re-derived here from the id using
 * the SAME rules as stickblade/server.py::_model_meta (prefix/suffix
 * tests), so the UI stays correct against either backend version.
 * est_turn_s can't be derived client-side (it comes from
 * brains._timeout_for), so when absent the latency segment is hidden
 * instead of printed (see ModelPicker). Idempotent — safe to apply
 * to both raw rows and already-normalized ones.
 */
export function normalizeModel(m) {
  if (!m || typeof m !== "object") return m;
  const id = m.id || "";
  const noApi = m.no_api ?? /^(mock|bot):/.test(id);
  return {
    ...m,
    no_api: noApi,
    provider:
      m.provider ??
      (noApi ? "scripted" : id.startsWith("groq:") ? "groq" : "openrouter"),
    tier:
      m.tier ??
      (noApi ? "no-api" : (id === "openrouter/free" || id.endsWith(":free")) ? "free" : "paid"),
    modes:
      m.modes ??
      (id.startsWith("bot:") ? ["macro"] : ["macro", "joint"]),
    // cooldown_s / est_turn_s / reasoning intentionally left as-is when
    // absent: unknown cooldown reads as "not throttled", unknown latency
    // hides the "up to Ns per turn" segment.
  };
}
