import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import type Keycloak from "keycloak-js";
import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage";
import { ComputeRequestJournal } from "./ComputeRequestJournal";
import { REFRESH_POLL_SECONDS, reportRefresh } from "./platformBridge";

export type Gate = { id: string; state: string; reason: string };
export type Processing = {
  state: "RUNNING" | "PAUSED" | "UNAVAILABLE";
  requested: boolean;
  command_available: boolean;
  blocker: string | null;
  revision: number;
};
export type QueueItem = {
  job_id: string;
  site_id: string;
  site_url: string;
  target_id?: string;
  target_url?: string;
  acceptance_id: string;
  recorded_at: string;
  admission_basis: string;
  admission_source?: "ADVANCE_SCREENING" | "USER_DOMAIN_LIST" | "USER_RESEARCH_TARGET";
  override_previous_stages?: boolean;
  state?: string;
  decision?: "SUITABLE" | "UNSUITABLE" | "REVIEW" | null;
  revision?: number;
  operator_decision?: boolean;
  operator_dry_run?: boolean;
  selection_source?: "MODEL" | "OPERATOR" | null;
  enrichment_state?: "PENDING" | "REVIEW" | "COMPLETED" | "NOT_REQUIRED" | null;
  review_reason?: string | null;
};
export type Overview = {
  owner: "deep-screening";
  snapshot_at: string;
  product_state: "IN_PROGRESS" | "OPERATIONAL";
  processing: Processing;
  input: {
    contracts: string[];
    scope_mode?: "INTERNET" | "USER_LIST" | "INTERNET_AND_USER_LIST";
    scope_revision?: number;
    queue_depth: number;
    received: number;
    user_list_domains: number;
    active: number;
    review: number;
    enrichment_pending: number;
    technical_failures: number;
    connected: boolean;
    error: string;
    items: QueueItem[];
  };
  activity: {
    completed_last_hour: number;
    completed_last_24_hours: number;
    observed_at: string;
  };
  surface: {
    sensor_candidates: number;
    suitable: number;
    unsuitable: number;
    sections: number;
    pages: number;
    packages: number;
  };
  model: {
    compute_mode: "OPAQUE_PROVIDER";
    state: string;
    blocker: string | null;
    release_digest: string | null;
    capabilities: string[];
    observed_at: string | null;
  };
  gates: Gate[];
};

const empty: Overview = {
  owner: "deep-screening",
  snapshot_at: "",
  product_state: "IN_PROGRESS",
  processing: { state: "UNAVAILABLE", requested: false, command_available: false, blocker: "DSS_MODEL_NOT_CONFIGURED", revision: 0 },
  input: { contracts: ["AdvanceScreeningSiteAccepted", "UserResearchTargetAdmittedV2"], scope_mode: "INTERNET", scope_revision: 0, queue_depth: 0, received: 0, user_list_domains: 0, active: 0, review: 0, enrichment_pending: 0, technical_failures: 0, connected: false, error: "Ожидание Kafka", items: [] },
  surface: { sensor_candidates: 0, suitable: 0, unsuitable: 0, sections: 0, pages: 0, packages: 0 },
  activity: { completed_last_hour: 0, completed_last_24_hours: 0, observed_at: "" },
  model: { compute_mode: "OPAQUE_PROVIDER", state: "NOT_CONFIGURED", blocker: "DSS_MODEL_NOT_CONFIGURED", release_digest: null, capabilities: ["INFERENCE"], observed_at: null },
  gates: [],
};

export async function bearer(keycloak: Keycloak | undefined): Promise<Record<string, string>> {
  if (!keycloak) throw new Error("DSS_UI_IDENTITY_REQUIRED");
  await keycloak.updateToken(30);
  if (!keycloak.token) throw new Error("DSS_UI_TOKEN_REQUIRED");
  return { Authorization: `Bearer ${keycloak.token}` };
}

function displayCount(value: number) {
  return Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString("ru-RU") : "—";
}

function displayHourlyRate(completedLast24Hours: number) {
  if (!Number.isSafeInteger(completedLast24Hours) || completedLast24Hours < 0) return "—";
  return new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(completedLast24Hours / 24);
}

function queueEta(depth: number, completedLast24Hours: number) {
  if (!Number.isSafeInteger(depth) || depth < 0 || !Number.isSafeInteger(completedLast24Hours) || completedLast24Hours < 0) return "Нет данных";
  if (depth === 0) return "Очередь обработана";
  if (completedLast24Hours === 0) return "Нет данных";
  const hours = depth * 24 / completedLast24Hours;
  if (hours < 1 / 60) return "Менее минуты";
  if (hours < 1) return `${Math.ceil(hours * 60)} мин`;
  if (hours < 24) return `${Math.ceil(hours)} ч`;
  return `${Math.ceil(hours / 24).toLocaleString("ru-RU")} дн`;
}

function Metric({ label, value, note, children }: { label: string; value: number | string; note?: string; children?: ReactNode }) {
  const rendered = typeof value === "number" ? displayCount(value) : value;
  return <div className={children ? "metric queue-depth-metric" : "metric"}><label>{label}</label><strong className="metric-value">{rendered}</strong>{note && <small>{note}</small>}{children}</div>;
}

export function QueueProcessingControl({ processing, keycloak }: { processing: Processing; keycloak?: Keycloak }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const active = processing.requested;
  const enabled = processing.command_available && !busy;
  const blocker = processing.blocker || "причина не сообщена";
  const guidance = blocker === "DSS_MODEL_NOT_CONFIGURED"
    ? `Вычислительная модель не подключена (код: ${blocker}). Запустите вычислительный модуль Глубокого скрининга и проверьте подключение в разделе «Состояние модели».`
    : blocker === "DSS_MODEL_UNREACHABLE"
      ? `Нет связи с вычислительной моделью (код: ${blocker}). Проверьте состояние отдельного модуля, сеть и mTLS; остановка модели не подтверждена.`
      : blocker === "DSS_MODEL_STOPPED"
        ? `Вычислительная модель остановлена (код: ${blocker}). Запустите отдельный модуль Глубокого скрининга и дождитесь состояния «Готова».`
        : blocker.startsWith("DSS_MODEL_")
          ? `Вычислительная модель недоступна (код: ${blocker}). Откройте сведения о модели и устраните указанную подтверждённую причину.`
          : `Управление обработкой недоступно (код: ${blocker}). Проверьте Process Control Глубокого скрининга.`;
  const label = processing.state === "RUNNING" ? "Обработка включена" : processing.state === "PAUSED" ? "Обработка выключена" : "Обработка недоступна";
  const command = async () => {
    setBusy(true);
    setError("");
    try {
      const authorization = await bearer(keycloak);
      const response = await fetch("/api/processes/worker/commands", {
        method: "POST",
        headers: { ...authorization, "Content-Type": "application/json" },
        body: JSON.stringify({ action: active ? "PAUSE" : "RESUME", expected_revision: processing.revision, rationale: "Команда из интерфейса Deep Screening" }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      window.location.reload();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Команда не выполнена");
      setBusy(false);
    }
  };
  return <div className="processing-control">
    <span className={`processing-state ${active ? "processing-enabled" : "processing-unavailable"}`} role="status">
      <span className="processing-state-indicator" aria-hidden="true" />{label}
    </span>
    <button type="button" className="processing-toggle" title={guidance} aria-label={active ? "Выключить обработку" : "Включить обработку"}
      disabled={!enabled} onClick={() => void command()}>{busy ? "Выполняется…" : active ? "Выключить" : "Включить"}</button>
    {processing.state === "UNAVAILABLE" && <small className="processing-help">{guidance}</small>}
    {error && <small className="processing-help error">Команда не выполнена: {error}</small>}
  </div>;
}

function GateList({ gates }: { gates: Gate[] }) {
  const labels: Record<string, { title: string; reason: string }> = {
    "durable-input-consumer": { title: "Приём заданий", reason: "Собственный Kafka consumer, inbox и очередь" },
    "model-connector": { title: "Вычислительная модель", reason: "Отдельный вычислительный модуль не подключён или не готов" },
    "surface-package-contract": { title: "Контракт и outbox", reason: "Контракты пакета и отзыва, собственный outbox" },
  };
  return <div className="queue process-list">{gates.map(gate => <article className="card process-card" key={gate.id}>
    <strong>{labels[gate.id]?.title ?? gate.id}</strong>
    <span>{gate.state === "BLOCKED" ? "Недоступен" : gate.state === "ONLINE" ? "Доступен" : "Неизвестно"}</span>
    <small>{gate.reason || labels[gate.id]?.reason || "Готово"}</small>
  </article>)}</div>;
}

export function ModelSummary({ model }: { model: Overview["model"] }) {
  const ready = model.state === "READY";
  const modeLabel = "Непрозрачный поставщик";
  const release = model.release_digest ? `${model.release_digest.slice(0, 18)}…` : "Не подключён";
  const stateLabel = model.state === "READY" ? "Модель готова"
    : model.state === "NOT_CONFIGURED" ? "Модель не настроена"
      : model.state === "STOPPED" ? "Модель остановлена"
        : model.state === "STARTING" ? "Модель запускается"
          : model.state === "BLOCKED" ? "Модель заблокирована"
            : model.state === "UNREACHABLE" ? "Нет связи с моделью"
              : "Состояние модели неизвестно";
  return <section className="summary model-summary" aria-label="Состояние модели">
    <div className="metric model-card"><span>Вычислительная модель</span><strong className="model-value">{release}</strong>
      <span className={`processing-state ${ready ? "processing-enabled" : "processing-unavailable"}`} role="status"><span className="processing-state-indicator" aria-hidden="true" />{stateLabel}</span>
      <details className="inline-details"><summary>Подробнее о модели</summary><dl className="details"><dt>Режим</dt><dd>{modeLabel}</dd><dt>Выпуск</dt><dd>{model.release_digest ?? "—"}</dd><dt>Состояние</dt><dd>{model.state}</dd><dt>Причина</dt><dd>{model.blocker ?? "—"}</dd><dt>Последнее наблюдение</dt><dd>{model.observed_at ?? "—"}</dd></dl></details>
    </div>
    <div className="metric model-card"><span>Режим вычисления</span><strong className="model-value">{modeLabel}</strong>
      <small>Реализация, модель и параметры принадлежат поставщику; сервис видит только контракт задачи и точный выпуск.</small>
      <span className={`processing-state ${ready ? "processing-enabled" : "processing-unavailable"}`}><span className="processing-state-indicator" aria-hidden="true" />{ready ? "Возможность подтверждена" : "Готовность не подтверждена"}</span>
    </div>
  </section>;
}

function hostname(siteUrl: string) {
  try {
    return new URL(siteUrl).hostname;
  } catch {
    return siteUrl;
  }
}

function admissionLabel(item: QueueItem) {
  return item.admission_source === "USER_DOMAIN_LIST"
    ? "Приоритетный допуск пользовательского списка"
    : "Принят Продвинутым отсевом";
}

function operatorError(detail: string | undefined, status: number): string {
  const messages: Record<string, string> = {
    DSS_LOCATION_OUTSIDE_SITE: "Все адреса должны принадлежать тому же сайту: схема, домен и порт должны совпадать с доменом задания.",
    DSS_OPERATOR_LOCATION_ROLE_INVALID: "Заполните понятное описание места длиной до 160 символов.",
    DSS_OPERATOR_LOCATION_DUPLICATE: "Один и тот же адрес нельзя добавить дважды.",
    DSS_OPERATOR_SUITABLE_WITHOUT_LOCATIONS: "Для положительного решения добавьте хотя бы одно значимое место.",
  };
  return detail && messages[detail] ? messages[detail] : `Решение не принято: HTTP ${status}${detail ? ` · ${detail}` : ""}`;
}

type QueueScope = "incoming" | "selected" | "rejected" | "operator";

const queueScopes: Array<{ id: QueueScope; label: string }> = [
  { id: "incoming", label: "Входящие" },
  { id: "selected", label: "Отобранные домены" },
  { id: "rejected", label: "Отсеяно" },
  { id: "operator", label: "Решения оператора" },
];

type OperatorLocation = { url: string; semantic_role: string };

export function OperatorDecisionDialog({ item, onClose, onApplied, keycloak }: {
  item: QueueItem; onClose: () => void; onApplied: () => void; keycloak?: Keycloak;
}) {
  const reasonDefaults = {
    SUITABLE: "Значимая поверхность подтверждена оператором",
    UNSUITABLE: "Домен не подходит для дальнейшего исследования",
  } as const;
  const [action, setAction] = useState<"SUITABLE" | "UNSUITABLE">("SUITABLE");
  const [reason, setReason] = useState<string>(reasonDefaults.SUITABLE);
  const [comment, setComment] = useState("");
  const [unknownScope, setUnknownScope] = useState("Модель должна проверить указания оператора и исследовать остальную доступную поверхность домена.");
  const [locations, setLocations] = useState<OperatorLocation[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [validationMessage, setValidationMessage] = useState("");
  const dialogRef = useRef<HTMLDialogElement>(null);
  useEffect(() => { if (!dialogRef.current?.open) dialogRef.current?.showModal(); }, []);
  const selectAction = (nextAction: "SUITABLE" | "UNSUITABLE") => {
    setReason(current => current === reasonDefaults[action] ? reasonDefaults[nextAction] : current);
    setAction(nextAction);
  };
  const updateLocation = (index: number, value: Partial<OperatorLocation>) => setLocations(current => current.map((location, position) => position === index ? { ...location, ...value } : location));
  const submit = async () => {
    setBusy(true); setError(""); setValidationMessage("");
    try {
      const authorization = await bearer(keycloak);
      const response = await fetch(`/api/jobs/${encodeURIComponent(item.job_id)}/decision`, {
        method: "POST", cache: "no-store", signal: AbortSignal.timeout(10000),
        headers: { ...authorization, "Content-Type": "application/json" },
        body: JSON.stringify({ action, reason, comment, unknown_scope: unknownScope,
          expected_revision: item.revision ?? 0,
          locations: action === "SUITABLE" ? locations : [] }),
      });
      const responseBody = await response.json().catch(() => ({})) as { dry_run?: boolean; detail?: string };
      if (response.status === 409) throw new Error("Задание изменилось. Обновите список и повторите решение.");
      if (!response.ok) throw new Error(operatorError(responseBody.detail, response.status));
      if (responseBody.dry_run) {
        setValidationMessage("Форма прошла проверку. Тестовое решение не сохранено и не учитывается в статистике.");
        setBusy(false);
        return;
      }
      onApplied();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Решение не подтверждено"); setBusy(false);
    }
  };
  return <dialog ref={dialogRef} className="owner-detail operator-dialog" aria-labelledby="operator-decision-title"
    onCancel={event => { event.preventDefault(); onClose(); }}>
    <form onSubmit={event => { event.preventDefault(); void submit(); }}>
      <h2 id="operator-decision-title">Решение по цели {item.target_url ?? item.site_url}</h2>
      <p className="hint">Положительное решение сразу отбирает домен, а указанные адреса и пояснения становятся директивой модели. Модель проверит их, дополнит карточку доказательствами и только после этого сможет создать пакет для следующего этапа.</p>
      {item.operator_dry_run && <p className="test-mode-notice" role="status">Режим проверки формы: решение будет проверено backend, но не сохранится, не создаст пакет и не попадёт в статистику.</p>}
      <fieldset className="decision-fieldset" disabled={busy}><legend>Решение</legend>
        <div className="decision-options">
          <label className={`decision-option decision-suitable ${action === "SUITABLE" ? "selected" : ""}`}>
            <input type="radio" name="decision" checked={action === "SUITABLE"} onChange={() => selectAction("SUITABLE")} />
            <span>Отобрать домен</span>
          </label>
          <label className={`decision-option decision-unsuitable ${action === "UNSUITABLE" ? "selected" : ""}`}>
            <input type="radio" name="decision" checked={action === "UNSUITABLE"} onChange={() => selectAction("UNSUITABLE")} />
            <span>Отсеять домен</span>
          </label>
        </div>
      </fieldset>
      {action === "SUITABLE" && <section className="operator-locations" aria-label="Указания модели">
        <h3>Указания модели</h3>
        <aside className="location-guide" aria-label="Как заполнить указания модели">
          <h4>Что здесь нужно указать</h4>
          <p>Можно оставить только решение об отборе домена или добавить известные вам полезные адреса. Это подсказки для исследования, а не готовые факты и не окончательный пакет.</p>
          <p>Для каждого адреса напишите, что модель должна там искать и почему этот материал может быть полезен.</p>
          <p>Модель обязана проверить адреса на этом же сайте, найти дополнительные точки и приложить доказательства. Если проверить указание не получится, карточка вернётся оператору с конкретной причиной.</p>
          <p>Структуру сайта и родительские связи заполнять не нужно. Следующий владелец сам выбирает и проверяет подходящие шаблоны получения данных.</p>
        </aside>
        {locations.map((location, index) => <fieldset key={index} disabled={busy} className="operator-location">
          <legend>Указание {index + 1}</legend>
          <label><span>Адрес</span><input type="url" required maxLength={4096} value={location.url} onChange={event => updateLocation(index, { url: event.target.value })} /><small className="field-help">Адрес на этом же сайте, который модель должна проверить. Другой домен, поддомен, схема или порт будут отклонены.</small></label>
          <label><span>Описание</span><input required maxLength={160} placeholder="Например: проверить обновления публичных реестров и наборов данных" value={location.semantic_role} onChange={event => updateLocation(index, { semantic_role: event.target.value })} /><small className="field-help">Коротко напишите, что именно нужно проверить и почему это может быть полезно.</small></label>
          <button type="button" className="quiet compact" onClick={() => setLocations(current => current.filter((_, position) => position !== index))}>Удалить указание</button>
        </fieldset>)}
        <button type="button" className="quiet compact" disabled={busy || locations.length >= 128} onClick={() => setLocations(current => [...current, { url: item.target_url ?? item.site_url, semantic_role: "" }])}>Добавить адрес для проверки</button>
      </section>}
      <label>Причина<input required maxLength={160} value={reason} disabled={busy} onChange={event => setReason(event.target.value)} /></label>
      <label>Что осталось неизвестным<textarea required maxLength={2000} value={unknownScope} disabled={busy} onChange={event => setUnknownScope(event.target.value)} /></label>
      <label>Комментарий<textarea maxLength={2000} value={comment} disabled={busy} onChange={event => setComment(event.target.value)} /></label>
      {validationMessage && <p className="validation-success" role="status">{validationMessage}</p>}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="dialog-actions"><button type="button" className="quiet compact" disabled={busy} onClick={onClose}>Отмена</button>
        <button type="submit" className={action === "UNSUITABLE" ? "danger" : undefined} disabled={busy}>{busy ? "Проверка…" : item.operator_dry_run ? "Проверить форму" : action === "SUITABLE" ? "Отобрать домен" : "Отсеять домен"}</button></div>
    </form>
  </dialog>;
}

export function QueuePanel({ input, keycloak, onReconciled }: { input: Overview["input"]; keycloak?: Keycloak; onReconciled?: () => void }) {
  const [scope, setScope] = useState<QueueScope>("incoming");
  const [search, setSearch] = useState("");
  const [decision, setDecision] = useState<QueueItem | null>(null);
  const query = search.trim().toLocaleLowerCase("ru-RU");
  const scoped = input.items.filter(item => scope === "incoming" ? ["PENDING", "ENRICHMENT_PENDING", "RETRY", "REVIEW"].includes(item.state ?? "PENDING")
    : scope === "selected" ? item.decision === "SUITABLE"
      : scope === "rejected" ? item.decision === "UNSUITABLE"
        : item.operator_decision === true);
  const items = scoped.filter(item => !query
    || hostname(item.target_url ?? item.site_url).toLocaleLowerCase("ru-RU").includes(query)
    || (item.target_url ?? item.site_url).toLocaleLowerCase("ru-RU").includes(query));
  return <section className="panel queue-overview" aria-label="Очереди заданий"><h2>Работа сервиса</h2>
    <ComputeRequestJournal keycloak={keycloak} onApplied={onReconciled} />
    <div className="tabs" aria-label="Категории заданий">{queueScopes.map(choice => <button type="button" key={choice.id}
      aria-pressed={scope === choice.id} onClick={() => setScope(choice.id)}>{choice.label}</button>)}</div>
    <p className="hint">Положительное решение оператора отбирает домен и передаёт модели директиву. Пакет публикуется только после проверенного модельного обогащения.</p>
    <label className="frontier-search"><span>Поиск по домену или URL</span><input type="search" maxLength={500}
      value={search} placeholder="example.org" onChange={event => setSearch(event.target.value)} /></label>
    {!input.connected && <p className="error" role="status">Kafka-проекция недоступна: {input.error}</p>}
    <div className="queue">{items.map(item => <article className="card" key={item.acceptance_id}>
      <strong>{hostname(item.target_url ?? item.site_url)}</strong><a href={item.target_url ?? item.site_url} target="_blank" rel="noreferrer">{item.target_url ?? item.site_url}</a>
      <small>{admissionLabel(item)} · {item.recorded_at ? new Date(item.recorded_at).toLocaleString("ru-RU") : "время неизвестно"}</small>
      <span className="status pending">{item.state === "ENRICHMENT_PENDING" ? "ОЖИДАЕТ ОБОГАЩЕНИЯ МОДЕЛЬЮ" : item.state === "REVIEW" && item.selection_source === "OPERATOR" ? "МОДЕЛЬ НЕ СМОГЛА ОБОГАТИТЬ · ТРЕБУЕТ УТОЧНЕНИЯ" : item.state === "REVIEW" ? "ТРЕБУЕТ РЕШЕНИЯ ОПЕРАТОРА" : item.decision === "SUITABLE" ? "ОТОБРАН" : item.decision === "UNSUITABLE" ? "ОТСЕЯН" : "ОЖИДАЕТ ГЛУБОКОГО СКРИНИНГА"}</span>
      {item.state === "REVIEW" && item.review_reason && <p className="card-reason">Причина возврата: {item.review_reason}</p>}
      {scope === "incoming" && <div className="queue-actions"><button type="button" onClick={() => setDecision(item)}>Решение оператора</button></div>}
    </article>)}
    {!items.length && <p className="empty">{query ? "В этой категории совпадений нет." : "В этой категории заданий нет."}</p>}</div>
    <nav className="pagination" aria-label="Навигация по страницам списка"><button className="quiet compact" type="button" disabled>Назад</button>
      <span>Страница 1 из 1 · Всего: {displayCount(items.length)}</span><button className="quiet compact" type="button" disabled>Далее</button></nav>
    {decision && <OperatorDecisionDialog item={decision} keycloak={keycloak} onClose={() => setDecision(null)} onApplied={() => window.location.reload()} />}
  </section>;
}

export function Dashboard({ data, error = "", stateView = false, onToggleView = () => undefined, keycloak, onReconciled }: {
  data: Overview; error?: string; stateView?: boolean; onToggleView?: () => void; keycloak?: Keycloak; onReconciled?: () => void;
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const detailsRef = useRef<HTMLDialogElement>(null);
  const publicationGate = data.gates.find(gate => gate.id === "surface-package-contract");
  useEffect(() => {
    if (detailsOpen && !detailsRef.current?.open) detailsRef.current?.showModal();
  }, [detailsOpen]);
  return <PlatformPage layout="filter"
    className="deep-app"
    title="Глубокий скрининг"
    description="Из принятых доменов отбираются домены для дальнейшего исследования."
    introActions={<button className="quiet compact" type="button" onClick={onToggleView}>{stateView ? "К очередям" : "Процессы и доставка"}</button>}
    afterContent={detailsOpen ? <dialog ref={detailsRef} className="owner-detail" aria-labelledby="owner-detail-title"
      onCancel={event => { event.preventDefault(); setDetailsOpen(false); }}><h2 id="owner-detail-title">Сохранённые данные владельца</h2>
      <details open><summary>Исходные данные и история</summary><pre>{JSON.stringify(data, null, 2)}</pre></details>
      <button className="quiet compact" type="button" onClick={() => setDetailsOpen(false)}>Закрыть</button></dialog> : undefined}
  >
    {error && <div className="error" role="alert">Не удалось обновить данные; сохранён последний подтверждённый снимок: {error}</div>}
    {!stateView && <>
    <section className="summary queue-summary" data-layout="three-by-two" aria-label="Показатели очереди">
      <Metric label="Домены в очереди" value={data.input.queue_depth}><QueueProcessingControl processing={data.processing} keycloak={keycloak} /></Metric>
      <Metric label="Из пользовательского списка" value={data.input.user_list_domains} />
      <Metric label="Отобранные домены" value={data.surface.suitable} />
      <Metric label="Отсеяно" value={data.surface.unsuitable} />
      <Metric label="Ожидают обогащения моделью" value={data.input.enrichment_pending} />
      <Metric label="Технические ошибки" value={data.input.technical_failures} />
    </section>
    <section className="summary throughput-summary" aria-label="Фактическая обработка">
      <Metric label="Обработано за последний час" value={data.activity.completed_last_hour} />
      <Metric label="Средняя скорость за последние 24 часа" value={displayHourlyRate(data.activity.completed_last_24_hours)} note="доменов/ч" />
      <Metric label="До обработки всей очереди" value={queueEta(data.input.queue_depth, data.activity.completed_last_24_hours)} />
    </section>
    <p className="metric-note">Очередь и исходы считают только текущие активные допуски. «Из пользовательского списка» показывает их часть, поступившую из действующей версии списка. «Отобранные домены» учитывает положительное решение оператора сразу. Обработанным домен считается только после завершённого модельного обогащения или окончательного отрицательного решения; ожидание модели обработкой не считается. Срок рассчитан для текущей автоматической очереди без новых поступлений.</p>
    <ModelSummary model={data.model} />
    <QueuePanel input={data.input} keycloak={keycloak} onReconciled={onReconciled} />
    </>}
    {stateView && <>
      <section className="panel"><h2>Процессы</h2><p className="hint">Приём, обработка и публикация независимы. Отсутствующая реализация не показывается как остановленный процесс.</p><GateList gates={data.gates} /></section>
      <section className="panel"><h2>Публикация в Kafka</h2><p>Проверенные моделью пакеты устойчиво сохраняются в собственном outbox и публикуются по v3-контрактам Deep Screening. Операторская директива отдельно в Kafka не выдаётся и не подменяет модельное доказательство.</p><span className={`processing-state ${publicationGate?.state === "ONLINE" ? "processing-enabled" : "processing-unavailable"}`}><span className="processing-state-indicator" aria-hidden="true" />{publicationGate?.state === "ONLINE" ? "Контракт и outbox доступны" : "Контракт или outbox недоступны"}</span></section>
    </>}
    <footer className="snapshot-footer"><span>Снимок данных: {data.snapshot_at ? new Date(data.snapshot_at).toLocaleString("ru-RU") : "—"}</span>
      <button className="quiet compact" type="button" onClick={() => setDetailsOpen(true)}>Исходный снимок</button></footer>
  </PlatformPage>;
}

export function App({ keycloak }: { keycloak: Keycloak }) {
  const [data, setData] = useState<Overview>(empty);
  const [error, setError] = useState("");
  const [stateView, setStateView] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      reportRefresh("LOADING");
      try {
        const authorization = await bearer(keycloak);
        const response = await fetch("/api/overview", { cache: "no-store", signal: AbortSignal.timeout(5000), headers: authorization });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const next = await response.json() as Overview;
        if (next.owner !== "deep-screening") throw new Error("unexpected owner");
        if (!stopped) {
          setData(next);
          setError("");
          reportRefresh("READY", new Date().toISOString());
        }
      } catch (cause) {
        if (!stopped) {
          setError(cause instanceof Error ? cause.message : "read failed");
          reportRefresh("ERROR");
        }
      } finally {
        if (!stopped) timer = setTimeout(() => void poll(), REFRESH_POLL_SECONDS * 1000);
      }
    };
    void poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [keycloak, revision]);
  return <Dashboard data={data} error={error} stateView={stateView} keycloak={keycloak} onToggleView={() => setStateView(value => !value)} onReconciled={() => setRevision(value => value + 1)} />;
}
