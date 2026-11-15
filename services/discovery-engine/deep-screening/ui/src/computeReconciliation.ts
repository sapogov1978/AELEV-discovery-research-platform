import type Keycloak from "keycloak-js";

export type ResolutionAction = "RETRY" | "ABANDON";
export type SubmissionState = "SENDING" | "RECEIVED" | "UNKNOWN" | "COMPLETED" | "NOT_SENT" | "RECONCILED";
export type Submission = {
  job_id: string; submission_id: string; version: string; attempt: number; state: SubmissionState;
  job_state: string; target_url?: string | null; can_reconcile: boolean; can_retry: boolean;
  request_digest: string; response_digest: string | null; recorded_at: string;
};
export type SubmissionPage = {schema_version: 1; items: Submission[]; offset: number; limit: number; total: number; state: "PENDING" | "ALL"};
export type SubmissionDetail = Submission & {
  schema_version: 1;
  job_version: string; request_body: string; request_format: "EXACT_UTF8_BYTES";
  response_body: string | null; response_format: "CANONICAL_JSON";
  command_ids: Record<ResolutionAction, string>;
  resolution: {action: ResolutionAction; actor: string; rationale: string; recorded_at: string} | null;
};
export type PreparedResolution = {jobId: string; submissionId: string; action: ResolutionAction; commandId: string; body: string};
export type ResolutionReceipt = {schema_version: 1; job_id: string; submission_id: string; action: ResolutionAction; submission_state: "RECONCILED"; job_state: string; actor: string; command_id: string};

const digest = /^sha256:[0-9a-f]{64}$/;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const states = new Set<unknown>(["SENDING", "RECEIVED", "UNKNOWN", "COMPLETED", "NOT_SENT", "RECONCILED"]);
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("INVALID_COMPUTE_JOURNAL");
  return value as Record<string, unknown>;
}
function common(value: unknown, jobId?: string): Record<string, unknown> {
  const row = object(value);
  if (typeof row.job_id !== "string" || !row.job_id || (jobId !== undefined && row.job_id !== jobId)
    || typeof row.submission_id !== "string" || !uuid.test(row.submission_id)
    || typeof row.version !== "string" || !digest.test(row.version)
    || typeof row.attempt !== "number" || !Number.isSafeInteger(row.attempt) || row.attempt < 1
    || !states.has(row.state) || typeof row.job_state !== "string"
    || typeof row.can_reconcile !== "boolean" || typeof row.can_retry !== "boolean"
    || typeof row.request_digest !== "string" || !digest.test(row.request_digest)
    || (row.response_digest !== null && (typeof row.response_digest !== "string" || !digest.test(row.response_digest)))
    || (row.target_url !== undefined && row.target_url !== null && typeof row.target_url !== "string")
    || typeof row.recorded_at !== "string" || !Number.isFinite(Date.parse(row.recorded_at))
    || (row.can_reconcile === true && !["SENDING", "RECEIVED", "UNKNOWN"].includes(String(row.state)))
    || (row.can_retry === true && row.can_reconcile !== true)) throw new Error("INVALID_COMPUTE_JOURNAL");
  return row;
}
export function pageValue(value: unknown): SubmissionPage {
  const page = object(value);
  if (page.schema_version !== 1 || !Array.isArray(page.items) || page.items.length > 50
    || ![page.offset, page.limit, page.total].every(v => typeof v === "number" && Number.isSafeInteger(v) && v >= 0)
    || (page.limit as number) < 1 || (page.limit as number) > 50
    || (page.state !== "PENDING" && page.state !== "ALL")) throw new Error("INVALID_COMPUTE_JOURNAL");
  for (const row of page.items) common(row);
  return page as unknown as SubmissionPage;
}
export function detailValue(value: unknown, jobId: string, submissionId: string): SubmissionDetail {
  const row = common(value, jobId);
  const commands = object(row.command_ids);
  if (row.schema_version !== 1 || row.submission_id !== submissionId
    || typeof row.job_version !== "string" || !digest.test(row.job_version)
    || row.request_format !== "EXACT_UTF8_BYTES" || row.response_format !== "CANONICAL_JSON"
    || typeof row.request_body !== "string" || (row.response_body !== null && typeof row.response_body !== "string")
    || (row.response_body === null) !== (row.response_digest === null)
    || ![commands.RETRY, commands.ABANDON].every(v => typeof v === "string" && uuid.test(v))) throw new Error("INVALID_COMPUTE_JOURNAL");
  if (row.resolution !== null) {
    const resolution = object(row.resolution);
    if ((resolution.action !== "RETRY" && resolution.action !== "ABANDON")
      || typeof resolution.actor !== "string" || typeof resolution.rationale !== "string"
      || typeof resolution.recorded_at !== "string") throw new Error("INVALID_COMPUTE_JOURNAL");
  }
  return row as unknown as SubmissionDetail;
}
export class JournalHttpError extends Error {
  constructor(public status: number, public detail: string) { super("HTTP " + status); }
}
export function prepareResolution(detail: SubmissionDetail, action: ResolutionAction, rationale: string): PreparedResolution {
  if (!detail.can_reconcile || (action === "RETRY" && !detail.can_retry)
    || !rationale.trim() || rationale.length > 1000) throw new Error("COMPUTE_RESOLUTION_NOT_ALLOWED");
  return {jobId: detail.job_id, submissionId: detail.submission_id, action,
    commandId: detail.command_ids[action],
    body: JSON.stringify({action, expected_job_version: detail.job_version,
      expected_submission_version: detail.version, rationale})};
}
export class ComputeJournalClient {
  constructor(private keycloak: Keycloak | undefined) {}
  private async request(path: string, signal: AbortSignal, prepared?: PreparedResolution): Promise<unknown> {
    if (!this.keycloak) throw new Error("COMPUTE_JOURNAL_AUTH_UNAVAILABLE");
    await this.keycloak.updateToken(30);
    if (!this.keycloak.token) throw new Error("COMPUTE_JOURNAL_AUTH_UNAVAILABLE");
    const response = await fetch("/api" + path, {method: prepared ? "POST" : "GET",
      credentials: "omit", cache: "no-store", signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
      headers: {Authorization: "Bearer " + this.keycloak.token, ...(prepared
        ? {"Content-Type": "application/json", "Idempotency-Key": prepared.commandId} : {})},
      body: prepared?.body});
    const value: unknown = await response.json().catch(() => undefined);
    if (!response.ok) {
      const error = value && typeof value === "object" ? (value as {detail?: unknown}).detail : undefined;
      throw new JournalHttpError(response.status, typeof error === "string" ? error.slice(0, 240) : "");
    }
    return value;
  }
  async page(offset: number, state: "PENDING" | "ALL", signal: AbortSignal): Promise<SubmissionPage> {
    const page = pageValue(await this.request(`/compute-submissions?offset=${offset}&limit=25&state=${state}`, signal));
    if (page.offset !== offset || page.limit !== 25 || page.state !== state) throw new Error("INVALID_COMPUTE_JOURNAL");
    return page;
  }
  async detail(jobId: string, submissionId: string, signal: AbortSignal): Promise<SubmissionDetail> {
    return detailValue(await this.request(`/jobs/${encodeURIComponent(jobId)}/compute-submissions/${encodeURIComponent(submissionId)}`, signal), jobId, submissionId);
  }
  async submit(prepared: PreparedResolution, signal: AbortSignal): Promise<ResolutionReceipt> {
    const value = object(await this.request(`/jobs/${encodeURIComponent(prepared.jobId)}/compute-submissions/${encodeURIComponent(prepared.submissionId)}/reconciliation`, signal, prepared));
    if (value.schema_version !== 1 || value.job_id !== prepared.jobId || value.submission_id !== prepared.submissionId
      || value.action !== prepared.action || value.command_id !== prepared.commandId
      || value.submission_state !== "RECONCILED" || typeof value.actor !== "string" || typeof value.job_state !== "string") throw new Error("UNCONFIRMED_COMPUTE_RESOLUTION");
    return value as unknown as ResolutionReceipt;
  }
}

