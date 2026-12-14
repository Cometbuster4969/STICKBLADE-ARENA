"""Global configuration for STICKBLADE ARENA."""
import os

# ---------------- Window ----------------
WIDTH, HEIGHT = 1280, 720
FPS = 60
FLOOR_Y = 64            # pymunk y of floor surface (y-up world)

# ---------------- Physics ----------------
GRAVITY = (0, -1150.0)
DT = 1.0 / 120.0        # physics substep
SUBSTEPS = 2            # substeps per rendered frame
SPACE_DAMPING = 0.99

# ---------------- Match rules ----------------
TURN_SECONDS = 3.0      # physics burst per turn ("long" pacing)
MAX_TURNS = 24
START_HP = 100.0
LLM_TIMEOUT = 30.0      # seconds before falling back to scripted move

# Damage model
SHARP_SPEED_MIN = 150.0     # below this, even a sharp zone only scratches
KILL_HEAD_SPEED = 660.0     # sharp hit to head at/above this speed = instant kill
DMG_SCALE = 0.055
DMG_CAP = 38.0
BLUNT_SPEED_MIN = 260.0
BLUNT_CAP = 6.0
HIT_COOLDOWN = 0.35         # s between damage ticks for same sword->part pair
SWING_COOLDOWN = 0.55       # s between ANY two damage events by one attacker

PART_MULT = {"head": 1.9, "torso": 1.25, "arm": 0.7, "leg": 0.8}

# ---------------- Sword geometry (local coords, +Y = blade direction) ----
SWORD_POMMEL = -34.0
SWORD_HANDLE = -26.0    # grip anchor
SWORD_TIP = 52.0
SWORD_TIP_FRAC = 0.72   # local-y above handle+frac*length counts as tip
SWORD_R = 2.6

ALL_ZONES = ["tip", "edge", "back_edge", "pommel"]

# ---------------- LLM API ----------------
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
OPENAI_MODEL = os.environ.get("STICKBLADE_OPENAI_MODEL", "gpt-4o-mini")
GEMINI_MODEL = os.environ.get("STICKBLADE_GEMINI_MODEL", "gemini-2.0-flash")

# OpenRouter: one key -> 100+ models (https://openrouter.ai/keys)
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OPENROUTER_BASE = "https://openrouter.ai/api/v1"

# Groq: independent OpenAI-compatible provider, 500+ tokens/sec, generous
# free tier (30 req/min, no daily cap on most models). Added specifically
# to remove the single-provider dependency on OpenRouter — when OR throttles
# or goes down, the retry ladder falls over to Groq automatically.
# Get a key at https://console.groq.com/keys.
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_BASE    = "https://api.groq.com/openai/v1"
# Models offered in the web arena (id -> display name).
# ":free" variants cost $0 (list verified live against the OpenRouter catalog
# 2026-06; the free pool rotates, so refresh occasionally).
ARENA_MODELS = {
    # ---- free ($0 with any OpenRouter key) — verified live 2026-06-22 ----
    # Cross-checked against https://openrouter.ai/api/v1/models — every id below
    # was on the live free roster the day this was committed. If a fight 404s,
    # the free pool has rotated; refresh by running tools/verify_models.py.
    # ---- OpenRouter :free tier (verified alive 2026-07-28) ----
    # OR periodically rotates :free suffixes off flagship models. Every
    # slug below was live-probed via /api/debug/openrouter_ping and
    # returned HTTP 200 (or 429 = alive-but-throttled, which is still
    # a working state — retry loop handles it). Do NOT re-add yanked
    # slugs without probing first; every one that 404s costs users
    # ~20s of retry-ladder time before falling to a buddy.
    #
    # REMOVED 2026-07-28 (all confirmed dead via live probe):
    #   meta-llama/llama-3.3-70b-instruct:free       -> yanked to paid
    #   meta-llama/llama-3.2-3b-instruct:free        -> yanked to paid
    #   qwen/qwen3-next-80b-a3b-instruct:free        -> yanked to paid
    #   qwen/qwen3-coder:free                        -> yanked to paid
    #   openai/gpt-oss-120b:free                     -> yanked to paid
    #   nousresearch/hermes-3-llama-3.1-405b:free    -> yanked to paid
    #   cognitivecomputations/dolphin-mistral-24b... -> yanked to paid
    #   poolside/laguna-m.1:free                     -> 404 (removed)
    #   poolside/laguna-xs.2:free                    -> 404 (slug renamed to -xs-2.1)
    #   liquid/lfm-2.5-1.2b-instruct:free            -> 404 (removed)
    # Those users who still want them: use BYOK panel with an OR key
    # that has paid access. The free pool no longer offers them.
    #
    # ADDED 2026-07-28 (verified alive):
    #   nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free  (multimodal reasoning)
    #   openrouter/free                                     (special auto-router)
    #   poolside/laguna-xs-2.1:free                         (correct slug for what was laguna-xs.2)
    #
    # ---- REMOVED 2026-12-14 (roster sync; refresh with tools/verify_models.py) ----
    # All absent from OpenRouter's live free catalog (12 :free entries,
    # openrouter.ai/api/v1/models checked 2026-12-08) and confirmed 404
    # "unavailable for free". A dead slug in the picker is the worst
    # kind of stale: it is the default pick, so EVERY match burned ~20s
    # of retry-ladder time on a guaranteed 404 before reaching buddies
    # (41 of 45 all-time scripted fallbacks fell in the last 3 months).
    #   openai/gpt-oss-20b:free                -> retired ~2026-08-24; last real serve 2026-09-22, 100% fallback since 2026-10-01
    #   nvidia/nemotron-3-super-120b-a12b:free -> replaced by nemotron-3.5-super-vl; last real serve 2026-10-12
    #   nvidia/nemotron-3-nano-30b-a3b:free    -> yanked; last real serve 2026-08-13
    #   nvidia/nemotron-nano-9b-v2:free        -> yanked
    #   cohere/north-mini-code:free            -> yanked; last real serve 2026-09-01
    #   poolside/laguna-xs-2.1:free            -> yanked; last real serve 2026-09-01
    # ---- ADDED 2026-12-14 (in live free catalog 2026-12-08; third-party
    # daily probes answered 7/7 on 2026-12-13 — run tools/verify_models.py
    # --live to reconfirm before relying on it) ----
    #   nvidia/nemotron-3.5-lightning:free     (fast mid/small-tier filler)
    "google/gemma-4-31b-it:free":                 "Gemma 4 31B",
    "google/gemma-4-26b-a4b-it:free":             "Gemma 4 26B A4B",
    "nvidia/nemotron-3-ultra-550b-a55b:free":     "Nemotron 3 Ultra 550B",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free": "Nemotron 3 Nano Omni Reasoning",
    "nvidia/nemotron-3.5-lightning:free":         "Nemotron 3.5 Lightning",
    "openrouter/free":                            "OpenRouter Auto-Router",
    # nex-agi/nex-n2-pro:free — pulled by OpenRouter (404 as of 2026-06-30)
    # ---- paid (cheap, billed via OpenRouter credits) ----
    "openai/gpt-4o-mini":                         "GPT-4o mini",
    # anthropic/claude-3.5-haiku — pulled by OpenRouter (404 as of 2026-06-30)
    # ---- Groq (independent provider, 500+ tok/s, 14,400 req/day free) ----
    # These are prefixed 'groq:' internally so the make_brain() router can
    # tell them apart from OpenRouter ids (which contain '/'). Free tier
    # ceiling is ~288x OpenRouter's — reserved as the primary failover
    # target when OpenRouter throttles.
    "groq:llama-3.3-70b-versatile":               "Llama 3.3 70B (Groq)",
    "groq:llama-3.1-8b-instant":                  "Llama 3.1 8B (Groq, fast)",
    # REMOVED 2026-07-XX: groq deprecated these — both 404 from Groq API,
    # confirmed via live match probe. Per Groq's docs deprecation page,
    # llama-4-scout + qwen3-32b are being wound down; migrate to
    # openai/gpt-oss-{20b,120b} + moonshotai/kimi-k2 which stay live.
    #   groq:meta-llama/llama-4-scout-17b-16e-instruct  -> 404
    #   groq:qwen/qwen3-32b                             -> 404
    "groq:openai/gpt-oss-120b":                   "GPT-OSS 120B (Groq)",
    "groq:openai/gpt-oss-20b":                    "GPT-OSS 20B (Groq)",
    "groq:deepseek-r1-distill-llama-70b":         "DeepSeek R1 Distill 70B (Groq)",
    "groq:moonshotai/kimi-k2-instruct":           "Kimi K2 (Groq)",
    # ---- no API needed ----
    "mock:duelist":                               "Mock Duelist (no API)",
    "mock:berserker":                             "Mock Berserker (no API)",
    # ---- non-LLM baseline bots (Tier-A #2) ----
    # Fixed-behavior reference opponents. Scale-independent y-axis
    # for the leaderboard: "GPT-OSS 120B beats ScriptedPro 78% of matches"
    # is a much more portable claim than a raw Elo number.
    "bot:random":                                 "🎲 Random Bot (baseline)",
    "bot:greedy":                                 "⚡ Greedy Attacker (baseline)",
    "bot:distance":                               "📏 Distance Bot (baseline)",
    "bot:pro":                                    "🏆 Scripted Pro (baseline)",
}

# ---------------- Colors (Toribash-ish dark arena) ----------------
C_BG_TOP = (16, 18, 26)
C_BG_BOT = (38, 42, 58)
C_FLOOR = (52, 56, 74)
C_FLOOR_LINE = (74, 80, 104)
C_P1 = (86, 220, 130)      # green  (GPT side default)
C_P2 = (90, 160, 255)      # blue   (Gemini side default)
C_P1_DARK = (40, 120, 66)
C_P2_DARK = (42, 80, 140)
C_BLADE = (214, 218, 230)
C_SHARP = (255, 70, 70)
C_GUARD = (212, 175, 96)
C_BLOOD = (190, 24, 36)
C_TEXT = (232, 234, 244)
C_DIM = (150, 154, 172)
C_HP_BACK = (60, 24, 28)
