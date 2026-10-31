import type Keycloak from "keycloak-js";

export type DecisionReason = "SUBJECT_MATCH" | "SUBJECT_MISMATCH" | "TECHNICAL" | "LEGAL";
export type ReviewItem = {job_id: string; attempt: number; text: string};

export class DecisionConflict extends Error {}

export class OperatorDecisionClient {
  constructor(private keycloak: Keycloak) {}

  async submit(item: ReviewItem, reason: DecisionReason, comment: string): Promise<void> {
    const body = JSON.stringify({action: reason === "SUBJECT_MATCH" ? "ACCEPT" : "REJECT",
      reason, comment, expected_attempt: item.attempt});
    await this.keycloak.updateToken(30);
    const response = await fetch("/api/jobs/" + encodeURIComponent(item.job_id) + "/decision", {
      method: "POST", credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(10000),
      headers: {Authorization: "Bearer " + this.keycloak.token, "Content-Type": "application/json"}, body,
    });
    if (response.status === 409) {
      throw new DecisionConflict();
    }
    if (!response.ok) throw new Error("HTTP " + response.status);
  }
}

export function decisionError(error: unknown, ru: boolean): string {
  if (error instanceof DecisionConflict) return ru
    ? "Задание изменилось. Обновите список или заново откройте «Подробнее»."
    : "The job changed. Refresh the list or reopen Details.";
  return ru ? "Решение не подтверждено. Можно повторить тот же запрос."
    : "Decision not confirmed. You can retry the same request.";
}
