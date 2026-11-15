import type Keycloak from "keycloak-js";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RecordEvidence } from "./ComputeRequestJournal";
import { ComputeJournalClient, JournalHttpError, detailValue, pageValue, prepareResolution, type SubmissionDetail } from "./computeReconciliation";

export function fixture(): SubmissionDetail {
  return {schema_version: 1, job_id: "owner-job", submission_id: "00000000-0000-4000-8000-000000000001",
    version: "sha256:" + "a".repeat(64), job_version: "sha256:" + "b".repeat(64), attempt: 1,
    state: "UNKNOWN", job_state: "REVIEW", can_reconcile: true, can_retry: true,
    request_digest: "sha256:" + "c".repeat(64), response_digest: null,
    recorded_at: "2026-11-11T18:00:00+00:00", request_body: '{"input":"<script>window.bad=1</script>"}',
    request_format: "EXACT_UTF8_BYTES", response_body: null, response_format: "CANONICAL_JSON", resolution: null,
    command_ids: {RETRY: "00000000-0000-4000-8000-000000000002", ABANDON: "00000000-0000-4000-8000-000000000003"}};
}
const signal = () => new AbortController().signal;
afterEach(() => {vi.restoreAllMocks(); vi.unstubAllGlobals();});

describe("explicit compute reconciliation", () => {
  it("uses the backend key and freezes identical retries without embedding authority", async () => {
    const detail = fixture(); const prepared = prepareResolution(detail, "RETRY", "Operator reviewed the uncertain request");
    const keycloak = {token: "owner-token", updateToken: vi.fn().mockResolvedValue(false)} as unknown as Keycloak;
    const reply = {schema_version: 1, job_id: detail.job_id, submission_id: detail.submission_id,
      action: "RETRY", submission_state: "RECONCILED", job_state: "RETRY", actor: "verified-subject", command_id: prepared.commandId};
    const fetch = vi.fn().mockRejectedValueOnce(new TypeError("Response lost"))
      .mockResolvedValueOnce(Response.json(reply));
    vi.stubGlobal("fetch", fetch);
    const client = new ComputeJournalClient(keycloak);
    await expect(client.submit(prepared, signal())).rejects.toThrow("Response lost");
    expect(fetch).toHaveBeenCalledTimes(1);
    await expect(client.submit(prepared, signal())).resolves.toEqual(reply);
    const first = fetch.mock.calls[0][1] as RequestInit, second = fetch.mock.calls[1][1] as RequestInit;
    expect(first.body).toBe(second.body);
    expect(first.headers).toEqual(second.headers);
    expect(first.headers).toMatchObject({"Idempotency-Key": detail.command_ids.RETRY, Authorization: "Bearer owner-token"});
    expect(Object.keys(JSON.parse(String(first.body))).sort()).toEqual(["action", "expected_job_version", "expected_submission_version", "rationale"]);
  });
  it("does not turn HTTP 200 with an unrelated receipt into success", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({schema_version: 1})));
    const client = new ComputeJournalClient({token: "owner", updateToken: vi.fn().mockResolvedValue(false)} as unknown as Keycloak);
    await expect(client.submit(prepareResolution(fixture(), "ABANDON", "Reviewed"), signal())).rejects.toThrow("UNCONFIRMED");
  });
  it("reports a stale view without automatically posting again", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json({detail: "OWNER_VIEW_CHANGED"}, {status: 409}));
    vi.stubGlobal("fetch", fetch);
    const client = new ComputeJournalClient({token: "owner", updateToken: vi.fn().mockResolvedValue(false)} as unknown as Keycloak);
    await expect(client.submit(prepareResolution(fixture(), "RETRY", "Reviewed"), signal())).rejects.toBeInstanceOf(JournalHttpError);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("fails closed when authentication is absent", async () => {
    const fetch = vi.fn(); vi.stubGlobal("fetch", fetch);
    await expect(new ComputeJournalClient(undefined).page(0, "PENDING", signal())).rejects.toThrow("AUTH_UNAVAILABLE");
    expect(fetch).not.toHaveBeenCalled();
  });
  it.each(["", " ", "x".repeat(1001)])("requires an explicit bounded reason", rationale => {
    expect(() => prepareResolution(fixture(), "RETRY", rationale)).toThrow("NOT_ALLOWED");
  });
  it("forbids a command on an in-flight or terminal request", () => {
    expect(() => prepareResolution({...fixture(), can_reconcile: false, can_retry: false}, "ABANDON", "Reviewed")).toThrow("NOT_ALLOWED");
    expect(() => detailValue({...fixture(), state: "COMPLETED"}, "owner-job", fixture().submission_id)).toThrow("INVALID");
  });
  it("does not accept a mismatched job or coerced action flags", () => {
    expect(() => detailValue(fixture(), "another-job", fixture().submission_id)).toThrow("INVALID");
    expect(() => detailValue({...fixture(), can_reconcile: "yes"}, "owner-job", fixture().submission_id)).toThrow("INVALID");
    expect(() => pageValue({schema_version: 1, items: [fixture()], offset: "0", limit: 25, total: 1, state: "PENDING"})).toThrow("INVALID");
  });
  it("escapes retained documents and labels the response representation", () => {
    const html = renderToStaticMarkup(<RecordEvidence detail={fixture()} ru />);
    expect(html).toContain("&lt;script&gt;"); expect(html).not.toContain("<script>");
    expect(html).toContain("канонический JSON"); expect(html).toContain("Ответ не сохранён");
  });
});

