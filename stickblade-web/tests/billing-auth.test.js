import { beforeEach, describe, expect, it, vi } from "vitest";

import { clearRequestKey, requestKey } from "@/lib/idempotency";

vi.mock("@/lib/auth", () => ({ getAccessToken: vi.fn() }));

import { api } from "@/lib/api";
import { getAccessToken } from "@/lib/auth";

describe("paid request retries", () => {
  it("reuses a key for the same semantic body without retaining BYOK secrets", () => {
    const ref = { current: { key: null, body: null } };
    const first = requestKey(ref, { model_a: "a/model", api_key: "sk-first-secret" });
    const second = requestKey(ref, { model_a: "a/model", api_key: "sk-rotated-secret" });
    expect(second).toBe(first);
    expect(ref.current.body).not.toContain("secret");
    clearRequestKey(ref);
    expect(requestKey(ref, { model_a: "a/model" })).not.toBe(first);
  });

  it("uses a new key when the semantic request changes", () => {
    const ref = { current: { key: null, body: null } };
    const first = requestKey(ref, { model_a: "a/model" });
    const second = requestKey(ref, { model_a: "b/model" });
    expect(second).not.toBe(first);
  });
});

describe("authenticated API boundary", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    global.fetch = vi.fn();
  });

  it("adds a bearer token only when a session exists", async () => {
    getAccessToken.mockResolvedValue("session-token");
    global.fetch.mockResolvedValue({ ok: true, json: async () => ({ ok: true }) });
    await api("/match", { method: "POST", auth: true });
    const headers = global.fetch.mock.calls[0][1].headers;
    expect(headers.get("Authorization")).toBe("Bearer session-token");

    getAccessToken.mockResolvedValue(null);
    await api("/match", { method: "POST", auth: true });
    const anonymousHeaders = global.fetch.mock.calls[1][1].headers;
    expect(anonymousHeaders.get("Authorization")).toBeNull();
  });

  it("preserves billing error codes for the account UI", async () => {
    getAccessToken.mockResolvedValue("session-token");
    global.fetch.mockResolvedValue({
      ok: false,
      status: 402,
      statusText: "Payment Required",
      json: async () => ({ detail: "insufficient credits", code: "insufficient_credits" }),
    });
    await expect(api("/match", { method: "POST", auth: true })).rejects.toMatchObject({
      message: "insufficient credits",
      code: "insufficient_credits",
      status: 402,
    });
  });
});
