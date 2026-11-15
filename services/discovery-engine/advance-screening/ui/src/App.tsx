import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { ReactNode } from "react";
import type Keycloak from "keycloak-js";
import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage";
import { OperatorDecisionForm, reviewItem } from "./OperatorDecisionForm";
import { DecisionConflict, OperatorDecisionClient, decisionError, type DecisionReason } from "./operatorDecision";
import { ModelSummary, assertModelStatus, type ModelStatus } from "./ModelSummary";
import { QueueProcessingControl } from "./QueueProcessingControl";
import { ComputeRequestJournal } from "./ComputeRequestJournal";
import { JobCategories, JobHistoryFilter } from "./JobNavigation";
import {
  embedded, getPlatformLanguage, reportRefresh, setPlatformLanguage, subscribePlatformLanguage,
} from "./platformBridge";
import {
  assertPreview, canReviewJob, canToggleProcessing, countStates, displayCompactNumber, displayCount, displayHourlyRate, displayQueueEta, queueEtaHours, jobRoute, jobState, jobsPath, PAGE_SIZE, safePageUrl,
  type Job, type Overview, type Queue, type Scope,
} from "./preview";

export function Metric({ title, value, language, hourly = false, children }: {
  title: string; value: unknown; language: string; hourly?: boolean; children?: ReactNode;
}) {
  const exact = hourly ? displayHourlyRate(value, language) : displayCount(value, language);
  const unit = language === "ru" ? "заданий/ч" : "jobs/h";
  const numeric = exact !== "—" && typeof value === "number" ? value / (hourly ? 24 : 1) : undefined;
  const formatted = displayCompactNumber(numeric, language);
  const match = language === "ru" ? formatted.match(/^(.+) (тыс\.|млн|млрд)$/) : formatted.match(/^(.+)(K|M|B)$/);
  return <div className={children ? "queue-depth-metric" : undefined}><label>{title}</label>
    <strong className="metric-value" title={hourly ? exact + " " + unit : exact}>
      {match?.[1] ?? formatted}{match?.[2] && <span className="metric-unit">{language === "ru" ? " " : ""}{match[2]}</span>}
      {hourly && <span className="metric-unit">{" " + unit}</span>}</strong>{children}</div>;
}

export function QueueEtaMetric({ queue, language }: {queue: Queue | undefined; language: string}) {
  const formatted = displayQueueEta(queueEtaHours(queue), language);
  const match = formatted.match(/^(.+) (дн|ч|мин|days|h|min)$/);
  return <div><label>{language === "ru" ? "До обработки всей очереди" : "Until the whole queue is processed"}</label>
    <strong className="metric-value" title={formatted}>{match
      ? <>{match[1]}<span className="metric-unit"> {match[2]}</span></> : formatted}</strong></div>;
}

export function JobCard({ job, ru, busy, decisionBusy = false, actionsDisabled = false, onDetails, onReview }: {
  job: Job; ru: boolean; busy: boolean; decisionBusy?: boolean; actionsDisabled?: boolean;
  onDetails: () => void; onReview?: (reason: DecisionReason) => void;
}) {
  const url = safePageUrl(job.url);
  const date = new Date(job.created_at);
  const route = job.state === "COMPLETED" ? job.outcome?.toLowerCase() : "incoming";
  return <article className="card">
    <strong>{url?.hostname ?? job.job_id}</strong>
    {url ? <a href={url.href} target="_blank" rel="noreferrer">{job.url}</a>
      : <span>{ru ? "Публичный URL не указан" : "Public URL not available"}</span>}
    <span className={"route-state route-" + route}>{jobRoute(job, ru)}</span>
    <span>{jobState(job.state, ru)}</span>
    <small>{ru ? "Поступило: " : "Received: "}{Number.isNaN(date.getTime()) ? "—" : date.toLocaleString(ru ? "ru-RU" : "en-US")}
      {" · "}{ru ? "Попыток: " : "Attempts: "}{displayCount(job.attempt, ru ? "ru" : "en")}</small>
    {job.error_code && <small>{ru ? "Код ошибки: " : "Error code: "}{job.error_code}</small>}
    <div className="card-actions">
      {onReview && canReviewJob(job) && <>
        <button disabled={busy || actionsDisabled} onClick={() => onReview("SUBJECT_MATCH")}>{ru ? "Передать далее" : "Pass on"}</button>
        <button className="danger" disabled={busy || actionsDisabled} onClick={() => onReview("SUBJECT_MISMATCH")}>{ru ? "Отсеять" : "Reject"}</button>
      </>}
      <button disabled={busy || actionsDisabled} onClick={onDetails}>
      {busy ? (ru ? "Загрузка…" : "Loading…") : (ru ? "Подробнее" : "Details")}</button></div>
    {decisionBusy && <small role="status">{ru ? "Применение решения…" : "Applying decision…"}</small>}
  </article>;
}

export function App({ keycloak }: { keycloak: Keycloak }) {
  const language = useSyncExternalStore(subscribePlatformLanguage, getPlatformLanguage, getPlatformLanguage);
  const ru = language === "ru";
  const [stateView, setStateView] = useState(() => typeof location !== "undefined" && new URLSearchParams(location.search).get("view") === "state");
  const [overview, setOverview] = useState<Overview>();
  const [modelStatus, setModelStatus] = useState<ModelStatus>();
  const [modelStale, setModelStale] = useState(true);
  const [snapshot, setSnapshot] = useState<{key: string; data: Queue}>();
  const [delivery, setDelivery] = useState<unknown>();
  const [publication, setPublication] = useState<unknown>();
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [offset, setOffset] = useState(0);
  const [scope, setScope] = useState<Scope>("queue");
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [detail, setDetail] = useState<unknown>();
  const [detailBusy, setDetailBusy] = useState("");
  const [decisionBusy, setDecisionBusy] = useState("");
  const [reviewError, setReviewError] = useState("");
  const decisionInFlight = useRef(false);
  const decisionClient = useRef<OperatorDecisionClient | undefined>(undefined);
  if (!decisionClient.current) decisionClient.current = new OperatorDecisionClient(keycloak);
  const detailRequest = useRef<AbortController | undefined>(undefined);
  const detailOpener = useRef<HTMLElement | null>(null);
  const [reading, setLoading] = useState(true);
  const [queueError, setQueueError] = useState<{key: string; message: string}>();
  const [commandBusy, setCommandBusy] = useState(false);
  const pendingCommand = useRef<{body: {action: string; expected_revision: number; rationale: string}} | undefined>(undefined);
  const commandInFlight = useRef(false);
  const path = jobsPath(scope, offset, query);
  const pendingSearch = search.trim() !== query;
  const queue = !stateView && !pendingSearch && snapshot?.key === path ? snapshot.data : undefined;
  const listError = !pendingSearch && queueError?.key === path ? queueError.message : undefined;
  const loading = !stateView && (reading || pendingSearch || (!queue && !listError));
  const selection = JSON.stringify([stateView, scope, search.trim(), offset]);
  const currentSelection = useRef(selection);
  currentSelection.current = selection;

  const request = useCallback(async (path: string, signal: AbortSignal): Promise<unknown> => {
    await keycloak.updateToken(30);
    const response = await fetch("/api" + path, {
      headers: { Authorization: "Bearer " + keycloak.token },
      signal, cache: "no-store", credentials: "omit",
    });
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
  }, [keycloak]);

  useEffect(() => {
    if (search.trim() === query) return;
    const timer = setTimeout(() => { setQuery(search.trim()); setOffset(0); }, 250);
    return () => clearTimeout(timer);
  }, [search, query]);

  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();
    async function poll() {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]);
        const next = assertPreview(await request("/overview", signal) as Overview);
        if (disposed) return;
        setOverview(next); setError("");
        if (stateView) {
          const data = await request("/publication", signal);
          if (disposed) return;
          setPublication(data);
          try {
            const legacy = await request("/delivery", signal);
            if (!disposed) setDelivery(legacy);
          } catch { /* Historical receipt availability does not block publication statistics. */ }
        }
        if (!stateView) {
          try {
            const model = assertModelStatus(await request("/model/status", signal) as ModelStatus);
            if (disposed) return;
            setModelStatus(model); setModelStale(false);
          } catch {
            if (!disposed) setModelStale(true);
          }
        }
        if (!disposed && stateView) reportRefresh("READY", new Date().toISOString());
      } catch (cause) {
        if (!disposed) {
          setModelStale(true);
          setError(cause instanceof Error ? cause.message : "Read failed");
          reportRefresh("ERROR");
        }
      } finally {
        if (!disposed) {
          timer = setTimeout(() => { void poll(); }, 5000);
        }
      }
    }
    void poll();
    return () => { disposed = true; controller.abort(); clearTimeout(timer); };
  }, [stateView, revision, request]);

  useEffect(() => {
    if (stateView || pendingSearch) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();
    async function poll() {
      setLoading(true); reportRefresh("LOADING");
      try {
        const result = await request(path, AbortSignal.any([controller.signal, AbortSignal.timeout(10000)])) as Queue;
        if (disposed) return;
        if (result.owner !== "advance-screening") throw new Error("Unexpected queue owner");
        const last = result.filtered_total ? Math.floor((result.filtered_total - 1) / PAGE_SIZE) * PAGE_SIZE : 0;
        if (offset > last) setOffset(last);
        setSnapshot({key: path, data: result}); setQueueError(undefined);
        reportRefresh("READY", new Date().toISOString());
      } catch (cause) {
        if (!disposed) {
          setQueueError({key: path, message: cause instanceof Error ? cause.message : "Read failed"});
          reportRefresh("ERROR");
        }
      } finally {
        if (!disposed) {
          setLoading(false);
          timer = setTimeout(() => void poll(), 5000);
        }
      }
    }
    void poll();
    return () => { disposed = true; controller.abort(); clearTimeout(timer); };
  }, [stateView, pendingSearch, path, revision, request]);

  useEffect(() => {
    detailRequest.current?.abort(); setDetail(undefined); setDetailBusy("");
  }, [selection]);

  useEffect(() => () => detailRequest.current?.abort(), []);
  useEffect(() => {
    if (detail === undefined) return;
    const opener = detailOpener.current ?? document.activeElement as HTMLElement | null;
    detailOpener.current = null;
    const dialog = document.querySelector<HTMLDialogElement>("#owner-detail");
    dialog?.showModal();
    return () => { dialog?.close(); opener?.focus(); };
  }, [detail]);

  function changeScope(next: Scope) { setScope(next); setOffset(0); setQuery(search.trim()); }
  async function toggleProcessing() {
    const worker = overview?.processes.processes.find(item => item.role === "worker");
    if (!worker || !canToggleProcessing(overview) || commandInFlight.current) return;
    commandInFlight.current = true;
    setCommandBusy(true);
    const action = worker.desired_state === "RUNNING" ? "PAUSE" : "RESUME";
    if (!pendingCommand.current || pendingCommand.current.body.expected_revision !== worker.revision) {
      pendingCommand.current = {body: {action, expected_revision: worker.revision,
        rationale: action === "PAUSE" ? "Operator stopped processing from the queue view" : "Operator enabled processing from the queue view"}};
    }
    try {
      await keycloak.updateToken(30);
      const response = await fetch("/api/processes/worker/commands", {method: "POST", credentials: "omit", cache: "no-store",
        headers: {Authorization: "Bearer " + keycloak.token, "Content-Type": "application/json"},
        body: JSON.stringify(pendingCommand.current.body), signal: AbortSignal.timeout(10000)});
      if (!response.ok) {
        if (response.status === 409) pendingCommand.current = undefined;
        throw new Error("HTTP " + response.status);
      }
      pendingCommand.current = undefined;
      setError("");
    } catch (cause) {
      setError((ru ? "Не удалось подтвердить команду: " : "Command not confirmed: ") + (cause instanceof Error ? cause.message : "Unknown error"));
    } finally {
      commandInFlight.current = false;
      setCommandBusy(false);
      setRevision(value => value + 1);
    }
  }
  async function showJob(job: Job) {
    const requestedSelection = selection;
    const opener = document.activeElement as HTMLElement | null;
    detailRequest.current?.abort();
    const controller = new AbortController();
    detailRequest.current = controller;
    setDetailBusy(job.job_id);
    try {
      const result = await request("/jobs/" + encodeURIComponent(job.job_id) + "/evidence",
        AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]));
      if (!controller.signal.aborted && currentSelection.current === requestedSelection) {
        detailOpener.current = opener;
        setDetail(result);
      }
    } catch {
      if (!controller.signal.aborted && currentSelection.current === requestedSelection) setError(ru ? "Не удалось прочитать сохранённые данные задания" : "Failed to read retained job data");
    } finally { if (!controller.signal.aborted && currentSelection.current === requestedSelection) setDetailBusy(""); }
  }

  async function applyDecision(job: Job, reason: DecisionReason) {
    if (overview?.mode !== "SERVICE" || !canReviewJob(job) || decisionInFlight.current) return;
    decisionInFlight.current = true;
    detailRequest.current?.abort();
    setDetailBusy("");
    setDecisionBusy(job.job_id); setReviewError("");
    try {
      const result = await request("/jobs/" + encodeURIComponent(job.job_id) + "/evidence", AbortSignal.timeout(10000));
      const item = reviewItem(result);
      if (!item || item.job_id !== job.job_id || item.attempt !== job.attempt) throw new DecisionConflict();
      await decisionClient.current!.submit(item, reason, "");
      setRevision(value => value + 1);
    } catch (cause) {
      setReviewError(decisionError(cause, ru));
      if (cause instanceof DecisionConflict) setRevision(value => value + 1);
    } finally {
      decisionInFlight.current = false;
      setDecisionBusy("");
    }
  }

  const jobs = overview?.jobs;
  const total = queue?.filtered_total;
  const operatorItem = overview?.mode === "SERVICE" ? reviewItem(detail) : undefined;
  const pageCount = total === undefined ? undefined : Math.max(1, Math.ceil(total / PAGE_SIZE));
  return <PlatformPage layout="filter"
    title={ru ? "Продвинутый отсев" : "Advanced screening"}
    description={ru ? "Тематическая оценка страниц после Базового отсева" : "Page relevance screening after Base Screening"}
    header={!embedded ? <header className="app-header">
      <div className="app-brand"><span className="brand-mark">D</span><div><strong>DRP</strong><span>Discovery Research Platform</span></div></div>
      <nav className="utility-nav" aria-label={ru ? "Настройки" : "Settings"}>
        <button className="quiet compact" onClick={() => setStateView(!stateView)}>{stateView ? (ru ? "Обзор" : "Overview") : (ru ? "Состояние" : "Status")}</button>
        <button className="quiet compact" onClick={() => setPlatformLanguage(ru ? "en" : "ru")}>{ru ? "EN" : "RU"}</button>
        <button className="quiet compact" disabled={loading} onClick={() => setRevision(value => value + 1)}>{ru ? "Обновить" : "Refresh"}</button>
        <button className="quiet compact" onClick={() => void keycloak.logout({redirectUri: location.origin})}>{ru ? "Выйти" : "Log out"}</button>
      </nav>
    </header> : undefined}
    introActions={<button className="quiet compact" onClick={() => setStateView(!stateView)}>{stateView ? (ru ? "К очередям" : "Back to queues") : (ru ? "Процессы и доставка" : "Processes and delivery")}</button>}
    afterContent={<dialog id="owner-detail" className="owner-detail" onCancel={event => { event.preventDefault(); setDetail(undefined); }}>
      <h2>{ru ? "Сохранённые данные владельца" : "Retained owner data"}</h2>
      {operatorItem && <OperatorDecisionForm key={operatorItem.job_id + ":" + operatorItem.attempt} item={operatorItem} keycloak={keycloak} ru={ru}
        onApplied={() => {setDetail(undefined); setReviewError(""); setRevision(value => value + 1);}} />}
      <details open={!operatorItem}><summary>{ru ? "Исходные данные и история" : "Source data and history"}</summary><pre>{JSON.stringify(detail, null, 2)}</pre></details>
      <button autoFocus onClick={() => setDetail(undefined)}>{ru ? "Закрыть" : "Close"}</button>
    </dialog>}
  >
      {error && <div className="error" role="alert">{ru ? "Не удалось обновить данные; сохранён последний подтверждённый снимок: " : "Refresh failed; the last confirmed snapshot is retained: "}{error}</div>}
      {!stateView && <>
        <section className="summary queue-summary" aria-label={ru ? "Показатели очереди" : "Queue metrics"}>
          <Metric title={ru ? "Заданий в очереди" : "Jobs in queue"} value={jobs?.queue?.depth} language={language}>
            <QueueProcessingControl overview={overview} busy={commandBusy} ru={ru} onToggle={() => void toggleProcessing()} />
          </Metric>
          <Metric title={ru ? "Принято от предыдущей ступени" : "Received from the previous stage"} value={jobs?.intake?.received_jobs ?? countStates(jobs)} language={language} />
          <Metric title={ru ? "Передано далее" : "Passed on"} value={jobs?.handoffs?.published_jobs} language={language} />
          <Metric title={ru ? "Отсеяно" : "Rejected"} value={jobs?.outcomes.rejected} language={language} />
          <Metric title={ru ? "Требуют решений оператора" : "Require operator decisions"} value={jobs?.queue?.operator_required} language={language} />
          <Metric title={ru ? "Технические ошибки" : "Technical failures"} value={countStates(jobs, ["FAILED"])} language={language} />
        </section>
        <section className="summary throughput-summary" aria-label={ru ? "Фактическая обработка" : "Actual processing"}>
          <Metric title={ru ? "Обработано за последний час" : "Processed in the last hour"} value={jobs?.activity.completed_last_hour} language={language} />
          <Metric title={ru ? "Средняя скорость за последние 24 часа" : "Average hourly rate over the last 24 hours"} value={jobs?.activity.completed_last_24_hours} language={language} hourly />
          <QueueEtaMetric queue={jobs} language={language} />
        </section>
        <p className="metric-note">{ru ? "Считаются задания, не уникальные домены. «Передано далее» — успешная публикация в Kafka, не подтверждение получателя. Неуверенные результаты ожидают оператора и не считаются завершённой обработкой. Средняя скорость — число завершённых заданий за скользящие 24 часа, делённое на 24, в заданиях/ч. Срок рассчитан для автоматической очереди по этой скорости без новых поступлений; при паузе — после возобновления. Техническая ошибка обработчика не является отсевом сайта." : "Counts refer to jobs, not unique domains. Passed on means successful Kafka publication, not recipient acknowledgment. Abstentions await an operator and do not count as completed processing. Hourly rate is completions over the rolling last 24 hours divided by 24. ETA uses this rate for the automatic queue without new arrivals; when paused, it applies after resumption. A processor failure is not a website rejection."}</p>
        <ModelSummary snapshot={modelStatus} stale={modelStale} ru={ru} />
      </>}
      {!stateView ? <section className="panel" aria-label={ru ? "Очереди заданий" : "Job queues"}>
        <h2>{ru ? "Работа сервиса" : "Service jobs"}</h2>
        <ComputeRequestJournal keycloak={keycloak} ru={ru} onApplied={() => setRevision(value => value + 1)} />
        <JobCategories scope={scope} ru={ru} onChange={changeScope} />
        <p className="hint">{ru ? "Неуверенные результаты находятся в очереди оператора. Новая допущенная версия модели проверяет их приоритетно; решения человека не пересматриваются автоматически. Решение передать далее само по себе не подтверждает доставку." : "Abstentions await operator decisions. A new admitted model reassesses them first; human decisions are not reconsidered automatically. A pass-on decision is not itself proof of delivery."}</p>
        <label className="frontier-search"><span>{ru ? "Поиск по домену или URL" : "Search by domain or URL"}</span>
          <input type="search" maxLength={500} value={search} placeholder="example.org" onChange={event => setSearch(event.target.value)} /></label>
        <p className="hint">{ru ? "Текст — подстрока; * — любое число символов, ? — один. Маска проверяется целиком по домену или URL: *.gov, *bank*. Для буквальных символов: \\*, \\?. Поиск сохраняется при смене вкладки." : "Text is a substring; * matches any sequence, ? one character. Masks match a whole domain or URL: *.gov, *bank*. Escape literal characters: \\*, \\?. Search is kept when switching tabs."}</p>
        <JobHistoryFilter scope={scope} ru={ru} onChange={changeScope} />
        <div className="queue" aria-busy={loading}>
          {listError && <p role="alert">{ru ? "Не удалось обновить выборку: " : "Selection refresh failed: "}{listError}</p>}
          {reviewError && <p role="alert">{reviewError}</p>}
          {queue?.items.map(job => <JobCard key={job.job_id} job={job} ru={ru} busy={detailBusy === job.job_id}
            decisionBusy={decisionBusy === job.job_id} actionsDisabled={decisionBusy !== "" || loading || Boolean(listError)}
            onDetails={() => void showJob(job)} onReview={overview?.mode === "SERVICE" ? reason => void applyDecision(job, reason) : undefined} />)}
          {!queue && <p className="empty">{loading ? (ru ? "Загрузка заданий…" : "Loading jobs…") : (ru ? "Выборка недоступна" : "Selection unavailable")}</p>}
          {queue && !queue.items.length && <p className="empty">{query ? (ru ? "В этой категории совпадений нет." : "No matches in this category.") : (ru ? "В этой категории заданий нет." : "No jobs in this category.")}</p>}
        </div>
        <nav className="pagination" aria-label={ru ? "Навигация по страницам списка" : "List pagination"}>
          <button className="quiet compact" disabled={loading || !queue || !offset} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>{ru ? "Назад" : "Previous"}</button>
          <span>{ru ? "Страница" : "Page"} {queue ? displayCount(Math.floor(offset / PAGE_SIZE) + 1, language) : "—"} {ru ? "из" : "of"} {displayCount(pageCount, language)} · {ru ? "Всего" : "Total"}: {displayCount(total, language)}</span>
          <button className="quiet compact" disabled={loading || total === undefined || offset + PAGE_SIZE >= total} onClick={() => setOffset(offset + PAGE_SIZE)}>{ru ? "Далее" : "Next"}</button>
        </nav>
      </section> : <>
        <section className="panel"><h2>{ru ? "Процессы" : "Processes"}</h2>
          <p className="hint">{ru ? "Приём, обработка и доставка независимы. Остановка обработки завершает текущее задание и сохраняет входящую очередь и историю." : "Intake, processing and delivery are independent. Stopping finishes the current job and preserves incoming jobs and history."}</p>
          <div className="queue">{overview?.processes.processes.map(process => <article className="card" key={process.role}>
            <strong>{({consumer: ru ? "Приём заданий" : "Job intake", worker: ru ? "Обработка" : "Processing", outbox: ru ? "Публикация" : "Publication", "durable-delivery": ru ? "Подтверждения доставки" : "Delivery receipts"} as Record<string, string>)[process.role] ?? process.role}</strong>
            <span>{process.desired_state === "PAUSED" ? (ru ? "Остановлен" : "Paused") : process.desired_state}</span>
            <small>{process.role} · {ru ? "Ревизия" : "Revision"}: {displayCount(process.revision, language)}</small>
          </article>)}</div>
          {!overview && <p>{ru ? "Состояние пока не получено" : "State not yet available"}</p>}
        </section>
        <section className="panel"><h2>{ru ? "Публикация в Kafka" : "Kafka publication"}</h2>
          <p>{ru ? "Принятие сайта и отзыв публикуются без назначения получателя. Подтверждение Kafka не означает обработку подписчиком." : "Site acceptances and revocations are published without naming a recipient. Kafka acknowledgment is not subscriber processing."}</p>
          <button className="quiet compact" disabled={publication === undefined} onClick={() => setDetail(publication)}>{ru ? "Состояние публикации" : "Publication status"}</button>
        </section>
        <section className="panel"><h2>{ru ? "История прежней доставки" : "Legacy delivery history"}</h2>
          <p>{ru ? "Сохранённые прежние адресные передачи и подтверждения. Новые публикации не создают задолженность получателю." : "Retained legacy addressed deliveries and receipts. New publications create no recipient debt."}</p>
          <p className="hint">{delivery === undefined ? (ru ? "Снимок пока не получен" : "Snapshot not yet available") : (ru ? "Снимок собственной истории доступен для просмотра." : "Owner-local history snapshot is available.")}</p>
          <button className="quiet compact" disabled={delivery === undefined} onClick={() => setDetail(delivery)}>{ru ? "Сохранённые записи доставки" : "Retained delivery records"}</button>
        </section>
      </>}
      <footer className="snapshot-footer"><span>{ru ? "Снимок данных: " : "Data snapshot: "}{jobs?.activity.observed_at ? new Date(jobs.activity.observed_at).toLocaleString(ru ? "ru-RU" : "en-US") : "—"}</span>
        <button className="quiet compact" disabled={!overview} onClick={() => setDetail(overview)}>{ru ? "Исходный снимок" : "Source snapshot"}</button></footer>
  </PlatformPage>;
}
