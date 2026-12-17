/* eslint-disable no-undef */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";

const apiMocks = vi.hoisted(() => ({
  getModels: vi.fn(),
  createMatch: vi.fn(),
  getMatch: vi.fn(),
  getReplay: vi.fn(),
  postVote: vi.fn(),
  getLeaderboard: vi.fn(),
  getLeaderboardObjective: vi.fn(),
  startKeepalive: vi.fn(() => () => {}),
  getIntegrity: vi.fn(),
  getDataQuality: vi.fn(),
}));

vi.mock("@/lib/api", () => apiMocks);
vi.mock("@/components/ReplayPlayer", () => ({
  default: () => <div data-testid="replay-player" />,
}));
vi.mock("@/components/WaitPanel", () => ({
  default: ({ matchId, cancelToken, onReady }) => (
    <button
      data-testid="finish-match"
      data-cancel-token={cancelToken || ""}
      onClick={() => onReady(matchId, null)}
    >
      Finish
    </button>
  ),
}));
vi.mock("@/components/SiteNav", () => ({
  default: () => null,
  SiteFooter: () => null,
}));

import Home from "@/app/page";
import VotePanel from "@/components/VotePanel";
import { RevealPanel } from "@/components/JudgePanels";
import { displayName } from "@/lib/models";
import { readPredictStreak, writePredictStreak, PREDICT_STREAK_KEY } from "@/lib/prefs";
import { tieBands } from "@/lib/rating-bands.mjs";

describe("review regression fixes (frontend)", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
    apiMocks.getModels.mockResolvedValue([
      { id: "mock:duelist", name: "Duelist", no_api: true },
      { id: "mock:berserker", name: "Berserker", no_api: true },
    ]);
    apiMocks.createMatch.mockResolvedValue({ match_id: "m1", cancel_token: "tok-1" });
    apiMocks.getReplay.mockResolvedValue({
      meta: { blind: true, fallback_turns: 0, total_turns: 2 },
      frames: [[100, 100, 1, 0]],
      events: [],
      thoughts: [],
    });
    apiMocks.postVote.mockResolvedValue({
      engine_winner_side: "a",
      model_a: "mock:duelist",
      model_b: "mock:berserker",
    });
    apiMocks.getLeaderboard.mockResolvedValue([]);
    apiMocks.getLeaderboardObjective.mockResolvedValue([]);
    apiMocks.getIntegrity.mockResolvedValue(null);
    apiMocks.getDataQuality.mockResolvedValue({
      summary: { evidence_level: "scripted_only", total_matches: 2 },
      models: [],
    });
  });

  it("VotePanel renders predictionLocked and integrityNote props", () => {
    render(
      <VotePanel
        onVote={vi.fn()}
        predictionLocked={true}
        integrityNote="Fighter B fell back on turn 2"
      />
    );
    expect(screen.getByText(/Prediction locked/i)).toBeTruthy();
    expect(screen.getByText(/Fighter B fell back on turn 2/i)).toBeTruthy();
  });

  it("shares predict streak key and migrates legacy scalar keys", () => {
    localStorage.setItem("sba.predictStreak", "3");
    localStorage.setItem("sba.predictBest", "5");
    localStorage.setItem("sba.predictWins", "7");
    localStorage.setItem("sba.predictTotal", "10");
    expect(readPredictStreak()).toEqual({ cur: 3, best: 5, wins: 7, total: 10 });

    writePredictStreak({ cur: 4, best: 5, wins: 8, total: 11 });
    expect(JSON.parse(localStorage.getItem(PREDICT_STREAK_KEY))).toEqual({
      cur: 4, best: 5, wins: 8, total: 11,
    });
    expect(readPredictStreak()).toEqual({ cur: 4, best: 5, wins: 8, total: 11 });
  });

  it("resolves display names for Groq models", () => {
    expect(displayName("groq:llama-3.3-70b-versatile")).toBe("Llama 3.3 70B (Groq)");
    expect(displayName("groq:openai/gpt-oss-120b")).toBe("GPT-OSS 120B (Groq)");
    expect(displayName("groq:moonshotai/kimi-k2-instruct")).toBe("Kimi K2 (Groq)");
  });

  it("labels >26 tie bands with spreadsheet-style letters", () => {
    const rows = Array.from({ length: 28 }, (_, i) => ({
      model: `m${i}`, rating: 2000 - i * 20, ci_low: 2000 - i * 20 - 1, ci_high: 2000 - i * 20 + 1,
    }));
    const bands = tieBands(rows);
    expect(bands[0].letter).toBe("a");
    expect(bands[25].letter).toBe("z");
    expect(bands[26].letter).toBe("aa");
    expect(bands[27].letter).toBe("ab");
  });

  it("Home.vote() unwraps getDataQuality().summary so DataQualityBanner stays accurate", async () => {
    render(<Home />);
    await waitFor(() => {
      expect(screen.getByText(/Scripted baseline only/i)).toBeTruthy();
    });

    const fightBtn = screen.getByRole("button", { name: /FIGHT/i });
    await waitFor(() => expect(fightBtn.disabled).toBe(false));
    fireEvent.click(fightBtn);

    const finishBtn = await screen.findByTestId("finish-match");
    expect(finishBtn.getAttribute("data-cancel-token")).toBe("tok-1");
    fireEvent.click(finishBtn);

    const voteGroup = await screen.findByRole("group", { name: /Tactical vote/i });
    fireEvent.click(within(voteGroup).getByRole("button", { name: /Fighter A/i }));
    const submitVote = await screen.findByRole("button", { name: /Submit vote/i });
    fireEvent.click(submitVote);

    await waitFor(() => {
      expect(apiMocks.postVote).toHaveBeenCalledTimes(1);
      expect(apiMocks.getDataQuality.mock.calls.length).toBeGreaterThanOrEqual(2);
    });
    expect(screen.getByText(/Scripted baseline only/i)).toBeTruthy();
    expect(screen.queryByText(/Real-provider data/i)).toBeNull();
  });

  it("RevealPanel surfaces wall-clock ceiling cutoffs", () => {
    render(
      <RevealPanel
        result={{
          canvas_a_model: "mock:duelist",
          canvas_b_model: "mock:berserker",
          names: { "mock:duelist": "Duelist", "mock:berserker": "Berserker" },
          engine_winner_side: "a",
          method: "points",
          elo_change: {},
        }}
        replay={{
          meta: {
            wall_clock_ceiling_hit: true,
            wall_clock_ceiling_s: 180,
            cutoff_reason: "wall_clock_ceiling",
            total_turns: 4,
            fallback_turns: 0,
          },
          events: [],
          thoughts: [],
        }}
        voteChoice="a"
        matchId="m-cutoff"
      />
    );
    expect(screen.getByText(/3-minute wall-clock ceiling/i)).toBeTruthy();
  });
});
