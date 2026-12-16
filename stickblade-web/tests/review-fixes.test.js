/* eslint-disable no-undef */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";

import VotePanel from "@/components/VotePanel";
import { displayName } from "@/lib/models";
import { readPredictStreak, writePredictStreak, PREDICT_STREAK_KEY } from "@/lib/prefs";
import { tieBands } from "@/lib/rating-bands.mjs";

describe("review regression fixes (frontend)", () => {
  beforeEach(() => {
    localStorage.clear();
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
});
