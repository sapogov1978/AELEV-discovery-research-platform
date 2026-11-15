import { useEffect, useId, useMemo, useRef, useState } from "react";
import type Keycloak from "keycloak-js";
import "./computeReconciliation.css";
import { ComputeJournalClient, JournalHttpError, prepareResolution,
  type PreparedResolution, type ResolutionAction, type Submission, type SubmissionDetail, type SubmissionPage } from "./computeReconciliation";

export function RecordEvidence({detail, ru}: {detail: SubmissionDetail; ru: boolean}) {
  return <details><summary>{ru ? "Сохранённые данные запроса и ответа" : "Retained request and response"}</summary>
    <p>{ru ? "Запрос: точные сохранённые UTF-8 данные." : "Request: exact retained UTF-8 bytes."}</p><pre>{detail.request_body}</pre>
    <p>{ru ? "Ответ: сохранённый канонический JSON, не исходная HTTP-сериализация." : "Response: retained canonical JSON, not the original HTTP serialization."}</p>
    <pre>{detail.response_body ?? (ru ? "Ответ не сохранён." : "No response was retained.")}</pre>
    <small>{detail.request_digest}{detail.response_digest ? " · " + detail.response_digest : ""}</small>
  </details>;
}
function stateLabel(state: Submission["state"], ru: boolean): string {
  const labels = {SENDING: ["Отправка записана", "Dispatch recorded"], RECEIVED: ["Ответ сохранён", "Response retained"],
    UNKNOWN: ["Исход не подтверждён", "Outcome unconfirmed"], COMPLETED: ["Результат зафиксирован", "Result committed"],
    NOT_SENT: ["HTTP-запрос не отправлен", "HTTP request was not sent"], RECONCILED: ["Разбор завершён", "Reconciled"]};
  return labels[state][ru ? 0 : 1];
}
export function ComputeRequestJournal({keycloak, ru = true, onApplied}: {keycloak?: Keycloak; ru?: boolean; onApplied?: () => void}) {
  const id = useId();
  const client = useMemo(() => new ComputeJournalClient(keycloak), [keycloak]);
  const [open, setOpen] = useState(false);
  const [scope, setScope] = useState<"PENDING" | "ALL">("PENDING");
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [page, setPage] = useState<SubmissionPage>();
  const [detail, setDetail] = useState<SubmissionDetail>();
  const [rationale, setRationale] = useState("");
  const [pending, setPending] = useState<PreparedResolution>();
  const [busy, setBusy] = useState(false);
  const [stale, setStale] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const currentRequest = useRef<AbortController | undefined>(undefined);
  const epoch = useRef(0);
  const inFlight = useRef(false);
  useEffect(() => () => { epoch.current += 1; currentRequest.current?.abort(); }, []);
  useEffect(() => { if (open && !dialog.current?.open) dialog.current?.showModal(); }, [open]);
  useEffect(() => {
    if (!open || pending) return;
    const sequence = ++epoch.current;
    const controller = new AbortController(); currentRequest.current?.abort(); currentRequest.current = controller;
    setBusy(true); setStale(false); setError(""); setDetail(undefined); setRationale("");
    void client.page(offset, scope, controller.signal).then(value => {
      if (sequence === epoch.current) setPage(value);
    }).catch(() => { if (sequence === epoch.current && !controller.signal.aborted) {
      setStale(true); setError(ru ? "Журнал не подтверждён. Обновите данные." : "Journal unavailable. Refresh the view.");
    }}).finally(() => { if (sequence === epoch.current) setBusy(false); });
    return () => controller.abort();
  // A command's pending/confirmed transition must not abort it or start a read.
  // Reads follow explicit view changes, and a frozen pending command is retained.
  }, [client, offset, open, revision, ru, scope]);
  function refresh() { if (inFlight.current) return; setPending(undefined); setDetail(undefined); setRationale(""); setNotice(""); setRevision(v => v + 1); }
  function close() { if (inFlight.current) return; currentRequest.current?.abort(); epoch.current += 1;
    dialog.current?.close(); setOpen(false); opener.current?.focus(); }
  async function inspect(item: Submission) {
    if (inFlight.current || pending) return;
    const sequence = ++epoch.current; const controller = new AbortController();
    currentRequest.current?.abort(); currentRequest.current = controller;
    inFlight.current = true; setBusy(true); setDetail(undefined); setRationale(""); setNotice(""); setError("");
    try { const value = await client.detail(item.job_id, item.submission_id, controller.signal);
      if (sequence === epoch.current) { setDetail(value); setStale(false); }
    } catch { if (sequence === epoch.current && !controller.signal.aborted) {
      setStale(true); setError(ru ? "Данные запроса не подтверждены. Обновите журнал." : "Request evidence unavailable. Refresh the journal.");
    }} finally { inFlight.current = false; if (sequence === epoch.current) setBusy(false); }
  }
  async function resolve(action?: ResolutionAction) {
    if (inFlight.current || !detail || stale) return;
    let prepared = pending;
    try { if (!prepared && action) prepared = prepareResolution(detail, action, rationale); }
    catch { setError(ru ? "Укажите причину и обновите данные перед решением." : "Provide a reason and refresh the evidence."); return; }
    if (!prepared) return;
    const sequence = ++epoch.current; const controller = new AbortController();
    currentRequest.current?.abort(); currentRequest.current = controller;
    inFlight.current = true; setPending(prepared); setBusy(true); setError(""); setNotice("");
    try {
      const receipt = await client.submit(prepared, controller.signal);
      if (sequence !== epoch.current) return;
      setPending(undefined); setRationale("");
      setNotice(receipt.action === "RETRY" ? (ru ? "Разрешение новой попытки записано. Состояние обработки сохранено." : "A new attempt was authorized. Processing control is unchanged.")
        : (ru ? "Работа завершена без повтора запроса и предметного решения." : "Work ended without another request or a domain verdict."));
      onApplied?.();
      try { const [nextDetail, nextPage] = await Promise.all([
        client.detail(prepared.jobId, prepared.submissionId, controller.signal), client.page(offset, scope, controller.signal)]);
        if (sequence === epoch.current) { setDetail(nextDetail); setPage(nextPage); setStale(false); }
      } catch { if (sequence === epoch.current) { setStale(true); setError(ru ? "Команда подтверждена, обновить журнал не удалось." : "Command confirmed; the journal refresh failed."); } }
    } catch (cause) {
      if (sequence !== epoch.current) return;
      if (cause instanceof JournalHttpError && cause.status === 409) {
        setPending(undefined); setStale(true);
        setError(ru ? "Запрос ещё выполняется, изменился или уже разобран. Обновите данные перед решением." : "The request is in progress, changed, or already resolved. Refresh before deciding.");
      } else if (cause instanceof JournalHttpError && [400, 422].includes(cause.status)) {
        setPending(undefined); setStale(true); setError(ru ? "Команда отклонена. Обновите данные." : "Command rejected. Refresh the evidence.");
      } else setError(ru ? "Результат команды не подтверждён. Можно повторить ту же команду с сохранённым ключом." : "Command outcome unconfirmed. You can repeat the same command with its retained key.");
    } finally { inFlight.current = false; if (sequence === epoch.current) setBusy(false); }
  }
  const locked = busy || Boolean(pending);
  return <>
    <button ref={opener} className="quiet compact" type="button" disabled={!keycloak} onClick={() => setOpen(true)}>{ru ? "Журнал запросов" : "Request journal"}</button>
    {open && <dialog ref={dialog} className="owner-detail compute-journal" aria-labelledby={id} onCancel={event => {event.preventDefault(); close();}}>
      <h2 id={id}>{ru ? "Запросы к вычислителю" : "Compute requests"}</h2>
      <p>{ru ? "Неопределённый ответ не разрешает автоматический повтор. Сначала изучите сохранённые данные." : "An uncertain outcome does not authorize an automatic retry. Review the retained evidence first."}</p>
      <div className="tabs"><button type="button" aria-pressed={scope === "PENDING"} disabled={locked} onClick={() => {setScope("PENDING"); setOffset(0); setDetail(undefined);}}>{ru ? "Ожидают разбора" : "Awaiting review"}</button>
        <button type="button" aria-pressed={scope === "ALL"} disabled={locked} onClick={() => {setScope("ALL"); setOffset(0); setDetail(undefined);}}>{ru ? "Вся история" : "All history"}</button>
        <button type="button" disabled={busy} onClick={refresh}>{ru ? "Обновить данные" : "Refresh evidence"}</button></div>
      {error && <p className="error" role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
      {busy && <p role="status">{ru ? "Ожидание подтверждения…" : "Waiting for confirmation…"}</p>}
      <div className="queue" aria-busy={busy}>{page?.items.map(item => <article className="card" key={item.submission_id}>
        <strong>{item.target_url || item.job_id}</strong><span>{stateLabel(item.state, ru)}</span>
        <small>{ru ? "Попытка " : "Attempt "}{item.attempt} · {new Date(item.recorded_at).toLocaleString(ru ? "ru-RU" : "en-US")}</small>
        <button type="button" disabled={locked} onClick={() => void inspect(item)}>{ru ? "Данные запроса" : "Request evidence"}</button>
      </article>)}{page && !page.items.length && <p>{ru ? "В этой выборке нет записей." : "No records in this selection."}</p>}</div>
      {page && <nav className="pagination" aria-label={ru ? "Страницы журнала" : "Journal pages"}>
        <button type="button" disabled={locked || page.offset === 0} onClick={() => {setDetail(undefined); setOffset(Math.max(0, offset - 25));}}>{ru ? "Назад" : "Previous"}</button>
        <span>{ru ? "Всего: " : "Total: "}{page.total}</span>
        <button type="button" disabled={locked || page.offset + page.limit >= page.total} onClick={() => {setDetail(undefined); setOffset(offset + 25);}}>{ru ? "Далее" : "Next"}</button></nav>}
      {detail && <section aria-label={ru ? "Разбор запроса" : "Request review"}>
        <h3>{stateLabel(detail.state, ru)}</h3><RecordEvidence detail={detail} ru={ru} />
        {detail.resolution && <p>{ru ? "Решение сохранено: " : "Recorded resolution: "}{detail.resolution.action === "RETRY" ? (ru ? "новая попытка разрешена" : "new attempt authorized") : (ru ? "без повтора" : "no further request")}{" · "}{detail.resolution.actor}{" · "}{detail.resolution.rationale}</p>}
        {detail.can_reconcile && <>
          <p>{ru ? "Предыдущий запрос мог уже выполниться. Новая попытка может повторить вычисление. Завершение без повтора не означает тематический отсев." : "The previous request may already have executed. A new attempt can repeat it. Ending without retry is not a domain rejection."}</p>
          <label><span>{ru ? "Причина решения" : "Reason for resolution"}</span><textarea value={rationale} maxLength={1000} disabled={locked || stale} onChange={event => setRationale(event.target.value)} /></label>
          {!pending && <div className="card-actions"><button type="button" disabled={busy || stale || !rationale.trim() || !detail.can_retry} onClick={() => void resolve("RETRY")}>{ru ? "Разрешить новую попытку" : "Authorize a new attempt"}</button>
            <button className="danger" type="button" disabled={busy || stale || !rationale.trim()} onClick={() => void resolve("ABANDON")}>{ru ? "Завершить без повтора" : "End without retry"}</button></div>}
        </>}
        {!detail.can_reconcile && ["SENDING", "RECEIVED", "UNKNOWN"].includes(detail.state) && <p>{ru ? "Разбор пока недоступен. Обновите данные после завершения срока выполнения." : "Review is not available yet. Refresh after the execution period ends."}</p>}
        {pending && <button type="button" disabled={busy || stale} onClick={() => void resolve()}>{ru ? "Повторить ту же команду" : "Repeat the same command"}</button>}
      </section>}
      <button type="button" disabled={busy} onClick={close}>{ru ? "Закрыть" : "Close"}</button>
    </dialog>}
  </>;
}

