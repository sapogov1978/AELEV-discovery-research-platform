import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import type Keycloak from "keycloak-js";
import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage";
import { ProcessControlPanel } from "@aelev/operator-ui-kit/ProcessControlPanel";
import { processRoleNames } from "./processRoleNames";
import {
  embedded,
  getPlatformLanguage,
  REFRESH_POLL_SECONDS,
  reportRefresh,
  setPlatformLanguage,
  subscribePlatformLanguage,
} from "./platformBridge";

const stateView = new URLSearchParams(typeof location === "undefined" ? "" : location.search).get("view") === "state";

type Language = "ru" | "en";

export interface BaseScreeningOverview {
  summary: string;
  accepted_events: number;
  quarantined_events: number;
  active_delegations: number;
  removed_delegations: number;
  frontier_by_state: Record<string, number>;
  frontier_by_route?: Record<"incoming" | "forwarded" | "rejected", number>;
  localizations_by_state: Record<string, number>;
  localization_oldest_open_seconds: number;
  pending_outbox: number;
  pending_transfers: number;
  snapshots: number;
  queue?: {
    depth: number;
    processing_active: boolean;
    observed_at: string;
  };
  triage_progress?: {
    completed_domains: number;
    completed_last_hour: number;
    completed_last_24_hours: number;
    last_completed_at: string | null;
  };
  processing_progress?: {
    forwarded_last_hour: number;
    rejected_last_hour: number;
    forwarded_last_24_hours: number;
    rejected_last_24_hours: number;
  };
}

type JsonObject = Record<string, unknown>;

interface FrontierItem {
  frontier_id: string;
  domain_name: string;
  url: string;
  state: string;
  state_explanation: string;
  route: "INCOMING" | "FORWARDED" | "REJECTED";
  route_explanation: string;
  last_reason_explanation?: string | null;
  triage_reason_explanations: string[];
  operator_decision?: "ACCEPT" | "REJECT" | null;
  operator_decision_ready?: boolean;
  operator_accept_ready?: boolean;
  operator_reject_ready?: boolean;
}

interface FrontierPage {
  items: FrontierItem[];
  total: number;
  limit: number;
  offset: number;
  previous_offset: number | null;
  next_offset: number | null;
}

interface ProcessItem {
  role: string;
  desired_state: "RUNNING" | "PAUSED" | "RESET_REQUESTED";
  effective_state: "RUNNING" | "PAUSED" | "RESET_REQUESTED" | "DRAINING";
  revision: number;
}

interface ProcessOverview {
  processes: ProcessItem[];
}

const FRONTIER_PAGE_SIZE = 25;
type FrontierScope = "incoming" | "forwarded" | "rejected";

export function overviewCounters(overview: BaseScreeningOverview | undefined) {
  if (!overview) return {
    queueDepth: undefined,
    localizationOpen: undefined,
    completedLastHour: undefined,
    hourlyThroughput: undefined,
    etaHours: undefined,
    processingActive: undefined,
  };
  const queueDepth = overview.queue?.depth ?? Object.entries(
    overview.frontier_by_state ?? {},
  ).reduce(
    (sum, [state, value]) =>
      ["PENDING", "DISCOVERED", "RUNNING", "RETRY_SCHEDULED", "RECHECK"].includes(state)
        ? sum + value
        : sum,
    0,
  );
  const localizationOpen = Object.entries(
    overview?.localizations_by_state ?? {},
  ).reduce(
    (sum, [state, value]) =>
      ["READY", "NOT_REQUIRED"].includes(state) ? sum : sum + value,
    0,
  );
  const progress = overview.processing_progress;
  const completedLastHour = progress
    ? progress.forwarded_last_hour + progress.rejected_last_hour
    : undefined;
  const completedLast24Hours = progress
    ? progress.forwarded_last_24_hours + progress.rejected_last_24_hours
    : undefined;
  const hourlyThroughput = completedLast24Hours === undefined
    ? undefined
    : completedLast24Hours / 24;
  const etaHours = queueDepth === 0
    ? 0
    : completedLast24Hours && completedLast24Hours > 0
      ? queueDepth * 24 / completedLast24Hours
      : undefined;
  return {
    queueDepth,
    localizationOpen,
    completedLastHour,
    hourlyThroughput,
    etaHours,
    processingActive: overview.queue?.processing_active,
  };
}

export function ProcessingBreakdown({ progress, language }: {
  progress: BaseScreeningOverview["processing_progress"];
  language: Language;
}) {
  if (!progress) return null;
  const text = copy[language];
  const rejected = progress.rejected_last_hour;
  const forwarded = progress.forwarded_last_hour;
  return (
    <p className="processing-breakdown">
      {`${text.lastHourBreakdown}: ${text.rejectedOutcome} ${formatExactNumber(rejected, language)} + ${text.forwardedOutcome} ${formatExactNumber(forwarded, language)} = ${formatExactNumber(rejected + forwarded, language)}`}
    </p>
  );
}

export function formatEta(hours: number | undefined, language: Language): string {
  const ru = language === "ru";
  if (hours === undefined || !Number.isFinite(hours)) {
    return ru ? "Нет данных" : "Not enough data";
  }
  if (hours === 0) return ru ? "Очередь обработана" : "Queue processed";
  if (hours < 1 / 60) return ru ? "Менее минуты" : "Less than a minute";
  if (hours < 1) return `${Math.ceil(hours * 60)} ${ru ? "мин" : "min"}`;
  if (hours < 24) return `${Math.ceil(hours)} ${ru ? "ч" : "h"}`;
  return `${Math.ceil(hours / 24).toLocaleString(ru ? "ru-RU" : "en-US")} ${ru ? "дн" : "days"}`;
}

export function formatCompactNumber(
  value: number | undefined,
  language: Language,
): string {
  if (value === undefined || !Number.isFinite(value)) return "—";
  const absolute = Math.abs(value);
  const units = language === "ru"
    ? [
        { threshold: 1_000_000_000, label: "млрд" },
        { threshold: 1_000_000, label: "млн" },
        { threshold: 1_000, label: "тыс." },
      ]
    : [
        { threshold: 1_000_000_000, label: "B" },
        { threshold: 1_000_000, label: "M" },
        { threshold: 1_000, label: "K" },
      ];
  const unit = units.find(({ threshold }) => absolute >= threshold);
  if (!unit) {
    return value.toLocaleString(language === "ru" ? "ru-RU" : "en-US", {
      maximumFractionDigits: 2,
    });
  }
  const scaled = value / unit.threshold;
  const formatted = scaled.toLocaleString(language === "ru" ? "ru-RU" : "en-US", {
    maximumFractionDigits: 2,
  });
  return `${formatted}${language === "ru" ? " " : ""}${unit.label}`;
}

function formatExactNumber(
  value: number | undefined,
  language: Language,
): string | undefined {
  return value?.toLocaleString(language === "ru" ? "ru-RU" : "en-US", {
    maximumFractionDigits: 2,
  });
}

function CompactMetricValue({
  value,
  language,
  suffix,
}: {
  value: number | undefined;
  language: Language;
  suffix?: string;
}) {
  const formatted = formatCompactNumber(value, language);
  if (formatted === "—") return <>—</>;
  const match = language === "ru"
    ? formatted.match(/^(.+) (тыс\.|млн|млрд)$/)
    : formatted.match(/^(.+)(K|M|B)$/);
  return <>
    {match?.[1] ?? formatted}
    {match?.[2] && <span className="metric-unit">{language === "ru" ? " " : ""}{match[2]}</span>}
    {suffix && <span className="metric-unit"> {suffix}</span>}
  </>;
}

function EtaMetricValue({ hours, language }: {
  hours: number | undefined;
  language: Language;
}) {
  const formatted = formatEta(hours, language);
  const match = formatted.match(/^(.+) (дн|ч|мин|days|h|min)$/);
  return match
    ? <>{match[1]}<span className="metric-unit"> {match[2]}</span></>
    : <>{formatted}</>;
}

export function frontierPath(
  scope: FrontierScope,
  search: string,
  offset = 0,
  limit = FRONTIER_PAGE_SIZE,
): string {
  const parameters = new URLSearchParams({
    scope,
    limit: String(limit),
    offset: String(offset),
  });
  const normalized = search.trim();
  if (normalized) parameters.set("search", normalized);
  return `/frontier/items?${parameters.toString()}`;
}

export function paginationState(total: number, offset: number, limit: number) {
  const pageCount = Math.max(1, Math.ceil(total / limit));
  const currentPage = Math.min(pageCount, Math.floor(offset / limit) + 1);
  return {
    currentPage,
    pageCount,
    canPrevious: offset > 0,
    canNext: offset + limit < total,
  };
}

function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function errorDetail(value: unknown): string | undefined {
  if (typeof value === "string") return value.trim() || undefined;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) {
    const messages = value.flatMap((item) => {
      if (!isJsonObject(item)) {
        const message = errorDetail(item);
        return message ? [message] : [];
      }
      const message = errorDetail(item.msg ?? item.message ?? item.detail ?? item.error);
      if (!message) return [];
      const location = Array.isArray(item.loc)
        ? item.loc.filter((part) => ["string", "number"].includes(typeof part)).join(".")
        : "";
      return [location ? `${location}: ${message}` : message];
    });
    return messages.length > 0 ? messages.join("; ") : undefined;
  }
  if (!isJsonObject(value)) return undefined;
  for (const key of ["message", "msg", "error", "detail", "code"] as const) {
    const message = errorDetail(value[key]);
    if (message) return message;
  }
  const facts = Object.entries(value)
    .filter(([, item]) => ["string", "number", "boolean"].includes(typeof item))
    .map(([key, item]) => `${key}: ${String(item)}`);
  return facts.length > 0 ? facts.join("; ") : undefined;
}

export function apiErrorMessage(
  status: number,
  statusText: string,
  path: string,
  body: unknown,
  method = "GET",
): string {
  const prefix = `HTTP ${status}${statusText ? ` ${statusText}` : ""} — ${method} ${path}`;
  const detail = isJsonObject(body) ? errorDetail(body.detail ?? body) : errorDetail(body);
  return detail ? `${prefix}: ${detail}` : prefix;
}

export function App({
  keycloak,
  baseScreeningApiUrl,
}: {
  keycloak: Keycloak;
  baseScreeningApiUrl: string;
}) {
  const language = useSyncExternalStore(subscribePlatformLanguage, getPlatformLanguage);
  const [status, setStatus] = useState(stateView);
  const [overview, setOverview] = useState<BaseScreeningOverview>();
  const [snapshot, setSnapshot] = useState<{key: string; data: FrontierPage}>();
  const [frontierOffset, setFrontierOffset] = useState(0);
  const [scope, setScope] = useState<FrontierScope>("incoming");
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [processOverview, setProcessOverview] = useState<ProcessOverview>();
  const [error, setError] = useState<string>();
  const [reading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const [queueError, setQueueError] = useState<{key: string; message: string}>();
  const [actionBusy, setActionBusy] = useState<string>();
  const [processingBusy, setProcessingBusy] = useState(false);
  const refreshSequence = useRef(0);
  const text = copy[language];
  const path = frontierPath(scope, debouncedSearch, frontierOffset);
  const pendingSearch = search.trim() !== debouncedSearch;
  const page = !pendingSearch && snapshot?.key === path ? snapshot.data : undefined;
  const frontier = page?.items ?? [];
  const frontierTotal = page?.total ?? 0;
  const listError = !pendingSearch && queueError?.key === path ? queueError.message : undefined;
  const loading = reading || pendingSearch || (!page && !listError);

  const request = useCallback(
    async <T,>(path: string, init: RequestInit = {}): Promise<T> => {
      await keycloak.updateToken(30);
      const headers = new Headers(init.headers);
      headers.set("Authorization", `Bearer ${keycloak.token}`);
      const response = await fetch(`${baseScreeningApiUrl}${path}`, {
        ...init,
        headers,
      });
      if (!response.ok) {
        const body: unknown = await response.json().catch(() => undefined);
        throw new Error(apiErrorMessage(
          response.status,
          response.statusText,
          path,
          body,
          init.method ?? "GET",
        ));
      }
      return (await response.json()) as T;
    },
    [baseScreeningApiUrl, keycloak],
  );

  // Mutations refresh the current selection, never a captured previous tab.
  const refresh = useCallback(async () => { setRevision(value => value + 1); }, []);

  const decide = useCallback(async (
    item: FrontierItem,
    action: "ACCEPT" | "REJECT",
  ) => {
    const actionKey = `${item.frontier_id}:${action}`;
    setActionBusy(actionKey);
    setError(undefined);
    try {
      await request(`/frontier/items/${encodeURIComponent(item.frontier_id)}/decision`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ action, comment: "" }),
      });
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setActionBusy(undefined);
    }
  }, [refresh, request]);

  const triageProcess = processOverview?.processes.find(
    (process) => process.role === "triage",
  );
  const processingDesired = triageProcess?.desired_state === "RUNNING";

  const toggleProcessing = useCallback(async () => {
    if (!triageProcess) return;
    setProcessingBusy(true);
    setError(undefined);
    try {
      await request("/processes/triage/commands", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          action: processingDesired ? "PAUSE" : "RESUME",
          expected_revision: triageProcess.revision,
          rationale: "Base Screening overview queue processing toggle",
        }),
      });
      await new Promise((resolve) => window.setTimeout(resolve, 750));
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setProcessingBusy(false);
    }
  }, [processingDesired, refresh, request, triageProcess]);

  useEffect(() => {
    const normalized = search.trim();
    if (normalized === debouncedSearch) return;
    const timer = window.setTimeout(() => {
      setFrontierOffset(0);
      setDebouncedSearch(normalized);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [search, debouncedSearch]);

  useEffect(() => {
    if (status) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();
    async function poll() {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]);
        const [nextOverview, nextProcesses] = await Promise.all([
          request<BaseScreeningOverview>("/overview", {signal}),
          request<ProcessOverview>("/processes", {signal}),
        ]);
        if (disposed) return;
        setOverview(nextOverview); setProcessOverview(nextProcesses); setError(undefined);
      } catch (reason) {
        if (!disposed) setError(reason instanceof Error ? reason.message : String(reason));
      } finally {
        if (!disposed) timer = setTimeout(() => void poll(), REFRESH_POLL_SECONDS * 1000);
      }
    }
    void poll();
    return () => { disposed = true; controller.abort(); clearTimeout(timer); };
  }, [request, revision, status]);

  useEffect(() => {
    if (status || pendingSearch) return;
    const sequence = ++refreshSequence.current;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function poll() {
      setLoading(true); reportRefresh("LOADING");
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]);
        const result = await request<FrontierPage>(path, {signal});
        if (refreshSequence.current !== sequence) return;
        const last = result.total ? Math.floor((result.total - 1) / FRONTIER_PAGE_SIZE) * FRONTIER_PAGE_SIZE : 0;
        if (frontierOffset > last) setFrontierOffset(last);
        setSnapshot({key: path, data: result}); setQueueError(undefined);
        reportRefresh("READY", new Date().toISOString());
      } catch (reason) {
        if (refreshSequence.current !== sequence) return;
        setQueueError({key: path, message: reason instanceof Error ? reason.message : String(reason)});
        reportRefresh("ERROR");
      } finally {
        if (refreshSequence.current === sequence) {
          setLoading(false);
          timer = setTimeout(() => void poll(), REFRESH_POLL_SECONDS * 1000);
        }
      }
    }
    void poll();
    return () => { ++refreshSequence.current; controller.abort(); clearTimeout(timer); };
  }, [path, pendingSearch, request, revision, status]);

  function changeScope(next: FrontierScope) {
    if (next === scope && frontierOffset === 0 && search.trim() === debouncedSearch) return;
    ++refreshSequence.current;
    setScope(next); setFrontierOffset(0); setDebouncedSearch(search.trim());
  }

  function changeView(next: boolean) {
    ++refreshSequence.current;
    setSnapshot(undefined); setStatus(next);
  }

  const counters = useMemo(() => overviewCounters(overview), [overview]);
  const pagination = paginationState(
    frontierTotal,
    frontierOffset,
    FRONTIER_PAGE_SIZE,
  );
  const processingPhase = triageProcess?.effective_state === "DRAINING"
    ? "STOPPING"
    : counters.processingActive
      ? "ON"
      : processingDesired
        ? "STARTING"
        : "OFF";
  const processingLabel = processingPhase === "ON"
    ? text.processingOn
    : processingPhase === "STARTING"
      ? text.processingStarting
      : processingPhase === "STOPPING"
        ? text.processingStopping
        : text.processingOff;
  if (status) {
    return (
      <main className="app-shell aelev-owner-ui">
        {!embedded && (
          <button className="quiet compact" onClick={() => changeView(false)}>
            {text.back}
          </button>
        )}
        <ProcessControlPanel
          delivery
          roleNames={processRoleNames}
          keycloak={keycloak}
          apiUrl={baseScreeningApiUrl}
          language={language}
        />
      </main>
    );
  }

  return (
    <PlatformPage layout="filter"
      title={text.title}
      description={text.subtitle}
      header={!embedded ? (
        <header className="app-header">
          <div className="app-brand">
            <span className="brand-mark">D</span>
            <div><strong>DRP</strong><span>Discovery Research Platform</span></div>
          </div>
          <nav className="utility-nav" aria-label={text.settings}>
            <button className="quiet compact" onClick={() => changeView(true)}>
              {text.status}
            </button>
            <button
              className="quiet compact"
              onClick={() => setPlatformLanguage(language === "ru" ? "en" : "ru")}
            >
              {language === "ru" ? "EN" : "RU"}
            </button>
            <button className="quiet compact" onClick={() => void refresh()}>
              {loading ? text.loading : text.refresh}
            </button>
            <button
              className="quiet compact"
              onClick={() => void keycloak.logout({ redirectUri: location.origin })}
            >
              {text.logout}
            </button>
          </nav>
        </header>
      ) : undefined}
    >
      {error && <div className="error" role="alert">{error}</div>}
      {listError && <div className="error" role="alert">{listError}</div>}
      <section className="summary queue-summary" aria-label={text.metrics}>
          <div className="queue-depth-metric">
            <label>{text.frontier}</label>
            <strong className="metric-value" title={formatExactNumber(counters.queueDepth, language)}>
              <CompactMetricValue value={counters.queueDepth} language={language} />
            </strong>
            {counters.processingActive !== undefined && (
              <div className="processing-control">
                <span className={`processing-state processing-${processingPhase.toLowerCase()}`}>
                  <span className="processing-state-indicator" aria-hidden="true" />
                  {processingLabel}
                </span>
                <button
                  type="button"
                  className="processing-toggle"
                  disabled={
                    !triageProcess
                    || processingBusy
                    || triageProcess.effective_state === "DRAINING"
                  }
                  onClick={() => void toggleProcessing()}
                >
                  {processingBusy
                    ? text.processingUpdating
                    : processingDesired
                      ? text.processingDisable
                      : text.processingEnable}
                </button>
              </div>
            )}
          </div>
          <div><label>{text.acceptedFromZones}</label><strong className="metric-value" title={formatExactNumber(overview?.active_delegations, language)}><CompactMetricValue value={overview?.active_delegations} language={language} /></strong></div>
          <div><label>{text.forwarded}</label><strong className="metric-value" title={formatExactNumber(overview?.frontier_by_route?.forwarded, language)}><CompactMetricValue value={overview?.frontier_by_route?.forwarded} language={language} /></strong></div>
          <div><label>{text.rejected}</label><strong className="metric-value" title={formatExactNumber(overview?.frontier_by_route?.rejected, language)}><CompactMetricValue value={overview?.frontier_by_route?.rejected} language={language} /></strong></div>
          <div><label>{text.localization}</label><strong className="metric-value" title={formatExactNumber(counters.localizationOpen, language)}><CompactMetricValue value={counters.localizationOpen} language={language} /></strong></div>
          <div><label>{text.pendingTransfers}</label><strong className="metric-value" title={formatExactNumber(overview?.pending_transfers, language)}><CompactMetricValue value={overview?.pending_transfers} language={language} /></strong></div>
        </section>
        <section className="summary throughput-summary" aria-label={text.throughputMetrics}>
          <div>
            <label>{text.completedLastHour}</label>
            <strong className="metric-value" title={formatExactNumber(counters.completedLastHour, language)}><CompactMetricValue value={counters.completedLastHour} language={language} /></strong>
            <ProcessingBreakdown progress={overview?.processing_progress} language={language} />
          </div>
          <div><label>{text.hourlyThroughput}</label><strong className="metric-value" title={formatExactNumber(counters.hourlyThroughput, language)}><CompactMetricValue value={counters.hourlyThroughput} language={language} suffix={counters.hourlyThroughput === undefined ? undefined : text.perHour} /></strong></div>
          <div><label>{text.queueEta}</label><strong className="metric-value"><EtaMetricValue hours={counters.etaHours} language={language} /></strong></div>
        </section>
        <p className="metric-note">{text.estimateBasis}</p>
        <section className="panel">
          <h2>{text.flow}</h2>
          <p>{text.flowText}</p>
          <p className="hint">{overview?.summary ?? text.waiting}</p>
        </section>
        <section className="panel">
          <div className="tabs">
            <button
              type="button"
              aria-pressed={scope === "incoming"}
              className={scope === "incoming" ? "active" : ""}
              onClick={() => changeScope("incoming")}
            >
              {text.incoming}
            </button>
            <button
              type="button"
              aria-pressed={scope === "forwarded"}
              className={scope === "forwarded" ? "active" : ""}
              onClick={() => changeScope("forwarded")}
            >
              {text.forwardedList}
            </button>
            <button
              type="button"
              aria-pressed={scope === "rejected"}
              className={scope === "rejected" ? "active" : ""}
              onClick={() => changeScope("rejected")}
            >
              {text.rejectedList}
            </button>
          </div>
          <label className="frontier-search">
            <span>{text.searchLabel}</span>
            <input
              type="search"
              maxLength={500}
              value={search}
              placeholder={text.searchPlaceholder}
              onChange={(event) => setSearch(event.target.value)}
            />
          </label>
          <p className="hint">{text.searchHint}</p>
          <div className="queue" aria-busy={loading}>
            {frontier.map((item) => (
              <article className="card" key={item.frontier_id}>
                <strong>{item.domain_name}</strong>
                <a href={item.url} target="_blank" rel="noreferrer">{item.url}</a>
                <span className={`route-state route-${item.route.toLowerCase()}`}>
                  {item.route_explanation}
                </span>
                <span>{item.state_explanation}</span>
                {item.last_reason_explanation
                  && !item.triage_reason_explanations.includes(item.last_reason_explanation)
                  && <i>{item.last_reason_explanation}</i>}
                {item.triage_reason_explanations.map((reason) => <i key={reason}>{reason}</i>)}
                {item.operator_decision && (
                  <span className="operator-decision-state">
                    {item.operator_decision === "ACCEPT"
                      ? text.operatorAccepted
                      : text.operatorRejected}
                  </span>
                )}
                <div className="card-actions" aria-label={text.operatorActions}>
                  <button
                    type="button"
                    disabled={
                      actionBusy !== undefined
                      || loading || Boolean(listError)
                      || !(item.operator_accept_ready ?? item.operator_decision_ready)
                      || item.operator_decision === "ACCEPT"
                    }
                    onClick={() => void decide(item, "ACCEPT")}
                  >
                    {actionBusy === `${item.frontier_id}:ACCEPT`
                      ? text.savingDecision
                      : text.acceptPage}
                  </button>
                  <button
                    type="button"
                    className="danger"
                    disabled={
                      actionBusy !== undefined
                      || loading || Boolean(listError)
                      || item.operator_reject_ready === false
                      || item.operator_decision === "REJECT"
                    }
                    onClick={() => void decide(item, "REJECT")}
                  >
                    {actionBusy === `${item.frontier_id}:REJECT`
                      ? text.savingDecision
                      : text.rejectPage}
                  </button>
                </div>
                {!(item.operator_accept_ready ?? item.operator_decision_ready) && (
                  <small className="decision-hint">{text.acceptNeedsProvenance}</small>
                )}
              </article>
            ))}
            {loading && frontier.length === 0 && <p className="empty">{text.loading}</p>}
            {!loading && frontier.length === 0 && !listError && <p className="empty">{text.empty}</p>}
          </div>
          {frontierTotal > 0 && (
            <nav className="pagination" aria-label={text.pagination}>
              <button
                type="button"
                className="quiet compact"
                disabled={loading || !pagination.canPrevious}
                onClick={() => setFrontierOffset(Math.max(0, frontierOffset - FRONTIER_PAGE_SIZE))}
              >
                {text.previous}
              </button>
              <span>
                {text.page} {pagination.currentPage.toLocaleString(language === "ru" ? "ru-RU" : "en-US")} {text.of} {pagination.pageCount.toLocaleString(language === "ru" ? "ru-RU" : "en-US")} · {text.total} {frontierTotal.toLocaleString(language === "ru" ? "ru-RU" : "en-US")}
              </span>
              <button
                type="button"
                className="quiet compact"
                disabled={loading || !pagination.canNext}
                onClick={() => setFrontierOffset(frontierOffset + FRONTIER_PAGE_SIZE)}
              >
                {text.next}
              </button>
            </nav>
          )}
        </section>
    </PlatformPage>
  );
}

const copy: Record<Language, Record<string, string>> = {
  ru: {
    title: "Базовый отсев",
    subtitle: "Сервис читает публичную страницу, сравнивает её с локализованной политикой, точно неподходящие страницы отсеивает, остальные передаёт дальше.",
    settings: "Настройки интерфейса",
    status: "Состояние",
    back: "Вернуться к обзору",
    refresh: "Обновить",
    loading: "Обновление…",
    logout: "Выйти",
    metrics: "Показатели базового отсева",
    frontier: "Всего в очереди",
    processingOn: "Обработка включена",
    processingOff: "Обработка выключена",
    processingStarting: "Обработка включается",
    processingStopping: "Обработка выключается",
    processingEnable: "Включить",
    processingDisable: "Выключить",
    processingUpdating: "Применяем…",
    acceptedFromZones: "Принято от зон",
    rejected: "Отсеяно — всего",
    forwarded: "Передано дальше — всего",
    localization: "Ожидают локализацию",
    pendingTransfers: "Ожидают передачи",
    throughputMetrics: "Скорость обработки",
    completedLastHour: "Обработано за последний час",
    lastHourBreakdown: "За час",
    rejectedOutcome: "отсеяно",
    forwardedOutcome: "передано",
    hourlyThroughput: "Средняя скорость за 24 часа",
    perHour: "заданий/час",
    queueEta: "До обработки всей очереди",
    estimateBasis: "Обработано — сумма отсеянных и переданных страниц за тот же период, включая ручные решения и технические результаты. Каждая страница учитывается один раз. Срок рассчитан по средней скорости последних 24 часов без новых поступлений. При выключенной обработке это оценка после её возобновления.",
    flow: "Граница ответственности",
    flowText: "Здесь нет моделей, обучения и собственного переводчика. Для нового языка сервис просит Policy Management Service подготовить локализацию политики.",
    waiting: "Ожидаем первые данные.",
    incoming: "Входящие",
    forwardedList: "Переданные",
    rejectedList: "Отсеянные",
    searchLabel: "Поиск страниц",
    searchPlaceholder: "Домен или URL",
    searchHint: "Текст — подстрока; * — любое число символов, ? — один. Маска проверяется целиком по домену или URL: *.gov, *bank*. Для буквальных символов: \\*, \\?. Поиск сохраняется при смене вкладки.",
    pagination: "Навигация по страницам списка",
    previous: "Назад",
    next: "Вперёд",
    page: "Страница",
    of: "из",
    total: "всего",
    empty: "В выбранном списке нет страниц.",
    operatorActions: "Ручное решение оператора",
    acceptPage: "Соответствует — передать дальше",
    rejectPage: "Не соответствует — отсеять",
    savingDecision: "Сохраняем…",
    acceptNeedsProvenance: "Передача недоступна без активного разрешённого происхождения страницы; ручной отсев доступен.",
    operatorAccepted: "Ручное решение: передать дальше",
    operatorRejected: "Ручное решение: отсеять",
  },
  en: {
    title: "Base screening",
    subtitle: "The service reads a public page, compares it with localized policy, rejects definite mismatches, and forwards everything else.",
    settings: "Interface settings",
    status: "Status",
    back: "Back to overview",
    refresh: "Refresh",
    loading: "Refreshing…",
    logout: "Sign out",
    metrics: "Base-screening metrics",
    frontier: "Frontier total",
    processingOn: "Processing enabled",
    processingOff: "Processing disabled",
    processingStarting: "Processing is starting",
    processingStopping: "Processing is stopping",
    processingEnable: "Enable",
    processingDisable: "Disable",
    processingUpdating: "Applying…",
    acceptedFromZones: "Received from zones",
    rejected: "Rejected — total",
    forwarded: "Forwarded — total",
    localization: "Awaiting localization",
    pendingTransfers: "Awaiting transfer",
    throughputMetrics: "Processing throughput",
    completedLastHour: "Processed in the last hour",
    lastHourBreakdown: "Last hour",
    rejectedOutcome: "rejected",
    forwardedOutcome: "forwarded",
    hourlyThroughput: "24-hour average throughput",
    perHour: "jobs/hour",
    queueEta: "Until the whole queue is processed",
    estimateBasis: "Processed is rejected plus forwarded pages in the same period, including operator decisions and technical outcomes. Each page counts once. ETA uses the last 24-hour average without new arrivals. When processing is disabled, it estimates the time after processing resumes.",
    flow: "Responsibility boundary",
    flowText: "There are no models, training jobs, or embedded translator here. For a new language, the service asks Policy Management Service to localize the policy.",
    waiting: "Waiting for the first data.",
    incoming: "Incoming",
    forwardedList: "Forwarded",
    rejectedList: "Rejected",
    searchLabel: "Search pages",
    searchPlaceholder: "Domain or URL",
    searchHint: "Text is a substring; * matches any sequence, ? one character. Masks match a whole domain or URL: *.gov, *bank*. Escape literal characters: \\*, \\?. Search is kept when switching tabs.",
    pagination: "List pagination",
    previous: "Previous",
    next: "Next",
    page: "Page",
    of: "of",
    total: "total",
    empty: "No pages in the selected list.",
    operatorActions: "Manual operator decision",
    acceptPage: "Matches — send onward",
    rejectPage: "Does not match — reject",
    savingDecision: "Saving…",
    acceptNeedsProvenance: "Sending onward requires active authorized provenance; manual rejection remains available.",
    operatorAccepted: "Manual decision: send onward",
    operatorRejected: "Manual decision: reject",
  },
};
