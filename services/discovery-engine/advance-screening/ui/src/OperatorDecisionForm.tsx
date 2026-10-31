import { useRef, useState } from "react";
import type Keycloak from "keycloak-js";
import { OperatorDecisionClient, decisionError, type DecisionReason, type ReviewItem } from "./operatorDecision";
export type { DecisionReason, ReviewItem } from "./operatorDecision";

export function reviewItem(value: unknown): ReviewItem | undefined {
  if (!value || typeof value !== "object") return undefined;
  const item = value as Record<string, unknown>;
  const initial = ["PENDING", "RETRY"].includes(String(item.state)) && item.initial_review_request != null;
  if (item.owner !== "advance-screening" || (!initial && (item.review_pending !== true
      || !["OPERATOR_REVIEW", "RUNNING", "RETRY", "FAILED"].includes(String(item.state))))
      || typeof item.job_id !== "string" || typeof item.attempt !== "number"
      || !Number.isSafeInteger(item.attempt) || item.attempt < (initial ? 0 : 1)) return undefined;
  const result = item.result as {documents?: {request?: {document?: {text?: unknown}}}[]} | undefined;
  const text = initial ? (item.initial_review_request as {document?: {text?: unknown}})?.document?.text
    : result?.documents?.[0]?.request?.document?.text;
  return typeof text === "string" && text.trim() ? {job_id: item.job_id, attempt: item.attempt, text} : undefined;
}

export function OperatorDecisionForm({item, keycloak, ru, onApplied, initialReason}: {
  item: ReviewItem; keycloak: Keycloak; ru: boolean; onApplied: () => void; initialReason?: DecisionReason;
}) {
  const [reason, setReason] = useState<DecisionReason | "">(initialReason ?? "");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const inFlight = useRef(false);
  const client = useRef<OperatorDecisionClient | undefined>(undefined);
  if (!client.current) client.current = new OperatorDecisionClient(keycloak);
  async function submit() {
    if (!reason || inFlight.current) return;
    inFlight.current = true;
    setBusy(true); setError("");
    try {
      await client.current!.submit(item, reason, comment);
      onApplied();
    } catch (cause) {
      setError(decisionError(cause, ru));
    } finally { inFlight.current = false; setBusy(false); }
  }
  return <form className="operator-decision" onSubmit={event => {event.preventDefault(); void submit();}}>
    <h3>{ru ? "Решение оператора" : "Operator decision"}</h3>
    <pre className="review-text">{item.text}</pre>
    <fieldset className="decision-options" disabled={busy}>
      <legend>{ru ? "Решение" : "Decision"}</legend>
      <label>{ru ? "Решение и причина" : "Decision and reason"}
        <select value={reason} onChange={event => setReason(event.target.value as DecisionReason)}>
          <option value="" disabled>{ru ? "Выберите решение…" : "Choose a decision…"}</option>
          <option value="SUBJECT_MATCH">{ru ? "Передать далее — соответствует тематике" : "Pass on — matches the subject"}</option>
          <option value="SUBJECT_MISMATCH">{ru ? "Отсеять — не соответствует тематике" : "Reject — off topic"}</option>
          <option value="TECHNICAL">{ru ? "Отсеять: SKIP — техническая неисправность сайта" : "Reject: SKIP — website technical failure"}</option>
          <option value="LEGAL">{ru ? "Отсеять — правовое ограничение" : "Reject — legal restriction"}</option>
        </select></label>
    </fieldset>
    <label>{ru ? "Комментарий (необязательно)" : "Comment (optional)"}<textarea maxLength={2000} value={comment} disabled={busy} onChange={event => setComment(event.target.value)} /></label>
    {error && <p role="alert">{error}</p>}
    <button type="submit" className={reason && reason !== "SUBJECT_MATCH" ? "danger" : undefined} disabled={busy || !reason}>
      {busy ? (ru ? "Отправка…" : "Sending…") : reason === "SUBJECT_MATCH" ? (ru ? "Передать далее" : "Pass on")
        : reason ? (ru ? "Отсеять" : "Reject") : (ru ? "Применить решение" : "Apply decision")}</button>
  </form>;
}
