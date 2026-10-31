import { afterEach, describe, expect, it, vi } from "vitest";
import type Keycloak from "keycloak-js";
import { DecisionConflict, OperatorDecisionClient, decisionError, type DecisionReason } from "./operatorDecision";

const item = {job_id: "review/one", attempt: 2, text: "Retained text"};
const keycloak = () => ({updateToken: vi.fn().mockResolvedValue(false), token: "synthetic-token"}) as unknown as Keycloak;

afterEach(() => vi.unstubAllGlobals());

describe("shared operator decision transport", () => {
  it.each([
    ["SUBJECT_MATCH", "ACCEPT"], ["SUBJECT_MISMATCH", "REJECT"],
    ["TECHNICAL", "REJECT"], ["LEGAL", "REJECT"],
  ] as const)("posts %s with authentication, exact attempt and optional comment", async (reason: DecisionReason, action) => {
    const fetcher = vi.fn().mockResolvedValue(new Response("{}", {status: 200}));
    vi.stubGlobal("fetch", fetcher);
    const identity = keycloak();
    await new OperatorDecisionClient(identity).submit(item, reason, "");
    expect(identity.updateToken).toHaveBeenCalledWith(30);
    const [path, init] = fetcher.mock.calls[0];
    expect(path).toBe("/api/jobs/review%2Fone/decision");
    expect(init).toMatchObject({method: "POST", cache: "no-store", credentials: "omit",
      headers: {Authorization: "Bearer synthetic-token", "Content-Type": "application/json"}});
    expect(init.headers).not.toHaveProperty("Idempotency-Key");
    expect(JSON.parse(init.body)).toEqual({action, reason, comment: "", expected_attempt: 2});
  });
  it("repeats exact bytes without a technical key, including after another card", async () => {
    const fetcher = vi.fn().mockRejectedValueOnce(new TypeError("synthetic network failure"))
      .mockResolvedValue(new Response("{}", {status: 200}));
    vi.stubGlobal("fetch", fetcher);
    const client = new OperatorDecisionClient(keycloak());
    await expect(client.submit(item, "SUBJECT_MATCH", "comment")).rejects.toThrow();
    await client.submit({...item, job_id: "another"}, "SUBJECT_MISMATCH", "");
    await client.submit(item, "SUBJECT_MATCH", "comment");
    expect(fetcher.mock.calls[0][1].body).toBe(fetcher.mock.calls[2][1].body);
    for (const [, init] of fetcher.mock.calls) expect(init.headers).not.toHaveProperty("Idempotency-Key");
  });
  it("sends the current decision and comment without a key", async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response("", {status: 503}));
    vi.stubGlobal("fetch", fetcher);
    const client = new OperatorDecisionClient(keycloak());
    await expect(client.submit(item, "SUBJECT_MATCH", "")).rejects.toThrow("HTTP 503");
    await expect(client.submit(item, "SUBJECT_MISMATCH", "new comment")).rejects.toThrow("HTTP 503");
    expect(JSON.parse(fetcher.mock.calls[1][1].body)).toMatchObject({action: "REJECT", comment: "new comment"});
    for (const [, init] of fetcher.mock.calls) expect(init.headers).not.toHaveProperty("Idempotency-Key");
  });
  it("reports conflicts explicitly and submits a refreshed attempt without a key", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(new Response("", {status: 409}))
      .mockResolvedValue(new Response("{}", {status: 200}));
    vi.stubGlobal("fetch", fetcher);
    const client = new OperatorDecisionClient(keycloak());
    await expect(client.submit(item, "SUBJECT_MATCH", "")).rejects.toBeInstanceOf(DecisionConflict);
    await client.submit({...item, attempt: 3}, "SUBJECT_MATCH", "");
    expect(JSON.parse(fetcher.mock.calls[1][1].body).expected_attempt).toBe(3);
    expect(fetcher.mock.calls[1][1].headers).not.toHaveProperty("Idempotency-Key");
    expect(decisionError(new DecisionConflict(), true)).toContain("Задание изменилось");
    expect(decisionError(new Error(), true)).toContain("не подтверждено");
  });
  it("does not dispatch when token refresh fails", async () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    const identity = keycloak();
    vi.mocked(identity.updateToken).mockRejectedValue(new Error("synthetic auth failure"));
    await expect(new OperatorDecisionClient(identity).submit(item, "SUBJECT_MATCH", "")).rejects.toThrow();
    expect(fetcher).not.toHaveBeenCalled();
  });
});
