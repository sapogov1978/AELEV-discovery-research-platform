import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type Keycloak from "keycloak-js";
import type { DataRefreshReporter } from "@aelev/operator-ui-kit/dataRefresh";
import { POLL_INTERVAL_MS, useSerialRefresh } from "@aelev/operator-ui-kit/polling";
import { ZoneLastDownload } from "./ZoneLastDownload";
import "./ZoneIngestionPanel.css";

type Language = "ru" | "en";

interface AccessGrant {
  state: string;
  expires_at: string;
  minimum_interval_seconds: number;
  last_verified_at?: string;
  last_verification_status?: string;
  provider_request_id?: string;
  provider_status?: string;
  provider_auto_renew?: boolean;
  provider_checked_at?: string;
}

interface ZoneRevision {
  revision_id: string;
  zone_name: string;
  state: string;
  desired_state: string;
  delegation_count?: number;
  next_checkpoint: number;
  provider_acquired_at?: string;
  updated_at: string;
  failure_code?: string;
  failure_detail?: string;
  download_expected_bytes?: number;
  downloaded_bytes?: number;
  transient_deleted_at?: string;
  transient_deleted_bytes?: number;
  transient_delete_reason?: string;
}

interface CzdsAvailability {
  download_url: string;
  available: boolean;
  first_seen_at: string;
  last_checked_at: string;
  last_seen_at: string;
}

export interface ZoneItem {
  zone_name: string;
  delegated: boolean;
  enabled: boolean;
  zone_type?: string;
  manager_name?: string;
  delegation_url?: string;
  catalog_refreshed_at: string;
  reason_code?: string;
  summary: string;
  next_acquisition_not_before?: string;
  access_grant?: AccessGrant;
  czds_availability?: CzdsAvailability;
  latest_revision?: ZoneRevision;
  current_revision?: ZoneRevision;
}

export function sortZonesForOperator(items: ZoneItem[]): ZoneItem[] {
  return [...items].sort((left, right) => {
    const leftGranted = left.access_grant?.state === "ACTIVE";
    const rightGranted = right.access_grant?.state === "ACTIVE";
    if (leftGranted !== rightGranted) return leftGranted ? -1 : 1;
    return left.zone_name.localeCompare(right.zone_name, "en", {
      sensitivity: "base",
    });
  });
}

export interface ZoneCoverageRow {
  zone_name: string;
  processed_zone_file_domains: number;
}

export interface ZoneCoverageSummary {
  processed_zone_file_domains: number;
  processed_zones: number;
  zones_with_domains: number;
}

export interface PublicationSummary {
  owner: "zone-ingestion";
  topic: "discovery.domain-delegation-deltas.v1";
  published_domains?: number;
  published_zones?: number;
  published_records: number;
  awaiting_publication_records: number;
  published_batches: number;
  awaiting_publication_batches: number;
  measured_at: string;
}

export function processedZoneDelegationCount(zone: ZoneItem): number | undefined {
  return [zone.latest_revision, zone.current_revision].find((revision) =>
    revision?.delegation_count !== undefined
    && Number.isSafeInteger(revision.delegation_count)
    && revision.delegation_count >= 0,
  )?.delegation_count;
}

function rootZoneCount(count: number, language: Language): string {
  if (language === "en") return `${count.toLocaleString()} root ${count === 1 ? "zone" : "zones"}`;
  const singular = count % 10 === 1 && count % 100 !== 11;
  return `${count.toLocaleString()} ${singular ? "корневой зоне" : "корневых зонах"}`;
}

export function buildZoneCoverage(zones: ZoneItem[]): ZoneCoverageRow[] {
  return zones.flatMap((zone) => {
    const count = processedZoneDelegationCount(zone);
    return count === undefined ? [] : [{
      zone_name: zone.zone_name,
      processed_zone_file_domains: count,
    }];
  }).sort((left, right) =>
    right.processed_zone_file_domains - left.processed_zone_file_domains
      || left.zone_name.localeCompare(right.zone_name, "en", { sensitivity: "base" }),
  );
}

export function summarizeZoneCoverage(rows: ZoneCoverageRow[]): ZoneCoverageSummary {
  const processedZoneFileDomains = rows.reduce(
    (sum, item) => sum + item.processed_zone_file_domains,
    0,
  );
  return {
    processed_zone_file_domains: processedZoneFileDomains,
    processed_zones: rows.length,
    zones_with_domains: rows.length,
  };
}

export function ZonePublicationDetails({ publication, language, dialogId, onClose }: {
  publication?: PublicationSummary; language: Language; dialogId: string; onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const ru = language === "ru";
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const scrollRoot = document.documentElement;
    const previousOverflow = scrollRoot.style.overflow;
    const previousPadding = scrollRoot.style.paddingRight;
    const previousOverscroll = scrollRoot.style.overscrollBehavior;
    const scrollbarWidth = window.innerWidth - scrollRoot.clientWidth;
    if (scrollbarWidth > 0) scrollRoot.style.paddingRight = `${parseFloat(getComputedStyle(scrollRoot).paddingRight) + scrollbarWidth}px`;
    scrollRoot.style.overflow = "hidden";
    scrollRoot.style.overscrollBehavior = "contain";
    // Cross-origin clipping is observable without accessing the host DOM.
    const viewportObserver = new IntersectionObserver(([entry]) => {
      const visible = entry?.intersectionRect;
      if (!visible || visible.height <= 64 || !element.isConnected) return;
      element.style.top = `${visible.top + 16}px`;
      element.style.maxHeight = `${visible.height - 32}px`;
      if (!element.open) element.showModal();
    });
    const measureViewport = () => { viewportObserver.unobserve(scrollRoot); viewportObserver.observe(scrollRoot); };
    const visibilityObserver = new IntersectionObserver(([entry]) => {
      if (element.open && entry && entry.intersectionRatio < .999) measureViewport();
    }, { threshold: 1 });
    measureViewport();
    visibilityObserver.observe(element);
    window.addEventListener("resize", measureViewport);
    return () => {
      viewportObserver.disconnect();
      visibilityObserver.disconnect();
      window.removeEventListener("resize", measureViewport);
      element.close();
      scrollRoot.style.overflow = previousOverflow;
      scrollRoot.style.paddingRight = previousPadding;
      scrollRoot.style.overscrollBehavior = previousOverscroll;
      if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
    };
  }, []);
  return <dialog ref={dialog} id={dialogId} className="zone-transfer-dialog" aria-labelledby={`${dialogId}-title`} onClose={onClose}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onClick={event => {
      if (event.target !== event.currentTarget) return;
      const bounds = event.currentTarget.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) onClose();
    }}>
    <header className="zone-transfer-dialog-heading"><h2 id={`${dialogId}-title`}>{ru ? "Публикация изменений в Kafka" : "Kafka change publication"}</h2><button type="button" className="quiet compact" onClick={onClose}>{ru ? "Закрыть" : "Close"}</button></header>
    <div className="zone-transfer-dialog-content">
      <p>{ru ? "Опубликовано — число доменов в последних полностью подтверждённых Kafka ревизиях каждой зоны. События NAMESERVERS_CHANGED, удаления, повторные появления и другие записи изменений доступны в технических подробностях, но не увеличивают число доменов. Это не подтверждение приёма каким-либо следующим сервисом. Неопубликованный outbox повторяется без срока давности, а принадлежащий Zone Ingestion topic не удаляет записи по времени или объёму." : "Published is the number of domains in each zone's latest revision fully acknowledged by Kafka. NAMESERVERS_CHANGED, removals, reintroductions, and other change records remain available in technical details but do not increase the domain count. This is not an acknowledgement from any downstream service. The unpublished outbox retries without an expiry, and the Zone Ingestion topic does not expire records by age or size."}</p>
      <pre>{JSON.stringify({ source: "GET /publication", publication: publication ?? null }, null, 2)}</pre>
    </div>
  </dialog>;
}

export function ZonePublicationMetric({ publication, language }: { publication?: PublicationSummary; language: Language }) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const dialogId = useId();
  const ru = language === "ru";
  const count = publication?.published_domains?.toLocaleString() ?? "—";
  const scope = publication?.published_zones === undefined
    ? (ru ? "число зон пока неизвестно" : "zone count unavailable")
    : (ru
        ? `доменов в ${rootZoneCount(publication.published_zones, language)}`
        : `domains across ${rootZoneCount(publication.published_zones, language)}`);
  return <section className="zone-transfer-metric">
    <span>{ru ? "Опубликовано в Kafka" : "Published to Kafka"}</span>
    <button type="button" className="metric-link zone-transfer-value" aria-haspopup="dialog" aria-controls={dialogId} aria-label={ru ? `${count} доменов опубликовано — показать правило расчёта` : `${count} domains published — show calculation`} onClick={() => setDetailsOpen(true)}><strong>{count}</strong></button>
    <p>{scope}</p>
    {publication?.measured_at && <small>{ru ? "Измерено" : "Measured"}: {new Date(publication.measured_at).toLocaleTimeString()}</small>}
    <div className="zone-transfer-details-action"><button type="button" aria-haspopup="dialog" aria-controls={dialogId} onClick={() => setDetailsOpen(true)}>{ru ? "Подробности публикации" : "Publication details"}</button></div>
    {detailsOpen && createPortal(<ZonePublicationDetails publication={publication} language={language} dialogId={dialogId} onClose={() => setDetailsOpen(false)} />, document.body)}
  </section>;
}

interface AcquisitionRequest {
  request_id: string;
  zone_name: string;
  request_kind: string;
  state: string;
  requested_at: string;
  completed_at?: string;
  revision_id?: string;
  result_code?: string;
}

interface ListResponse<T> {
  items: T[];
}

interface RunsResponse extends ListResponse<ZoneRevision> {
  acquisition_requests: AcquisitionRequest[];
  sync_runs?: ZoneSyncRun[];
}

interface ZoneSyncRun {
  run_id: string;
  operation: "IANA_CATALOGUE_SYNC" | "CZDS_ACCESS_SYNC";
  state: string;
  scheduled_for: string;
  started_at: string;
  completed_at?: string;
  next_scheduled_at?: string;
  result_count?: number;
  error_code?: string;
  error_detail?: string;
}

type OidcTokenSource = Pick<Keycloak, "token" | "updateToken">;

const activeStates = new Set([
  "SCHEDULED",
  "DOWNLOADING",
  "NORMALIZING",
  "COMMITTED",
  "DIFFING",
  "OUTBOX_READY",
  "RETRY_WAIT",
  "PAUSED",
]);

function dateTime(value: string | undefined, language: Language): string {
  if (!value) return "—";
  return new Intl.DateTimeFormat(language === "ru" ? "ru-RU" : "en-GB", {
    dateStyle: "medium",
    timeStyle: "medium",
  }).format(new Date(value));
}

export function isScheduledAttemptOverdue(
  nextScheduledAt: string | undefined,
  state: string,
  now = Date.now(),
): boolean {
  if (!nextScheduledAt || state === "RUNNING") return false;
  const scheduled = Date.parse(nextScheduledAt);
  return Number.isFinite(scheduled) && scheduled < now;
}

export function describeNextScheduledAttempt(
  nextScheduledAt: string | undefined,
  state: string,
  language: Language,
  now = Date.now(),
): string {
  const formatted = dateTime(nextScheduledAt, language);
  if (!isScheduledAttemptOverdue(nextScheduledAt, state, now)) return formatted;
  return language === "ru"
    ? `${formatted} · просрочено: новый запуск не зафиксирован`
    : `${formatted} · overdue: no new run was recorded`;
}

export function describeZoneReason(code: string | undefined, language: Language): string {
  if (!code) return language === "ru" ? "готова к получению" : "ready for acquisition";
  const ru: Record<string, string> = {
    NOT_IN_CURRENT_IANA_CATALOGUE: "зона отсутствует в текущем каталоге IANA",
    ZONE_DISABLED: "обработка выключена оператором",
    NO_ACTIVE_CZDS_GRANT: "ICANN CZDS не предоставил доступ к файлу зоны",
    CZDS_GRANT_INACTIVE: "разрешение ICANN CZDS сейчас не действует",
    CZDS_GRANT_NOT_YET_ACTIVE: "срок разрешения ICANN CZDS ещё не начался",
    CZDS_GRANT_EXPIRED: "срок разрешения ICANN CZDS истёк",
    PREVIOUS_REVISION_NOT_PUBLISHED: "предыдущая ревизия ещё не полностью опубликована",
    CZDS_MINIMUM_INTERVAL_ACTIVE: "ещё не прошёл обязательный интервал между загрузками",
    CZDS_ACCESS_DISCOVERED_GRANT_METADATA_REQUIRED: "ICANN CZDS возвращает файл зоны, но не вернул действующее решение о доступе; автоматическое получение заблокировано до следующей сверки",
  };
  return language === "ru" ? (ru[code] ?? code) : code;
}

export function describeRunState(state: string, language: Language): string {
  const ru: Record<string, string> = {
    REQUESTED: "ожидает worker",
    CLAIMED: "принято worker",
    COMPLETED: "выполнено",
    SCHEDULED: "запланировано",
    DOWNLOADING: "загружается",
    NORMALIZING: "нормализуется",
    COMMITTED: "проверенный снимок сохранён",
    DIFFING: "сравнивается с предыдущей ревизией",
    OUTBOX_READY: "изменения готовы к публикации",
    PUBLISHED: "полностью опубликовано",
    PAUSED: "приостановлено",
    RETRY_WAIT: "ожидает повтор",
    CANCELLED: "отменено",
    FAILED: "ошибка",
    EXPIRED: "неполная загрузка удалена после смены суток",
    RUNNING: "выполняется",
    SUCCEEDED: "выполнено",
  };
  return language === "ru" ? (ru[state] ?? state) : state;
}

export function describeSyncResult(
  operation: "IANA_CATALOGUE_SYNC" | "CZDS_ACCESS_SYNC",
  language: Language,
): string {
  if (operation === "IANA_CATALOGUE_SYNC") {
    return language === "ru" ? "Зон в каталоге IANA" : "Zones in the IANA catalogue";
  }
  return language === "ru" ? "Зон с доступом ICANN CZDS" : "Zones accessible through ICANN CZDS";
}

export async function fetchWithOidc(
  keycloak: OidcTokenSource,
  url: string,
  init?: RequestInit,
  fetcher: typeof fetch = fetch,
): Promise<Response> {
  await keycloak.updateToken(30);
  const send = () => fetcher(url, {
    ...init,
    headers: {
      Authorization: `Bearer ${keycloak.token}`,
      "Content-Type": "application/json",
      ...init?.headers,
    },
  });
  let response = await send();
  if (response.status === 401) {
    await keycloak.updateToken(-1);
    response = await send();
  }
  return response;
}

export function ZoneIngestionPanel({
  keycloak,
  apiUrl,
  language,
  onCoverageChange,
  onInspectZone,
  onDataRefresh,
}: {
  keycloak: Keycloak;
  apiUrl: string;
  language: Language;
  onCoverageChange?: (summary: ZoneCoverageSummary) => void;
  onInspectZone?: (zoneName: string) => void;
  onDataRefresh?: DataRefreshReporter;
}) {
  const [zones, setZones] = useState<ZoneItem[]>([]);
  const [publication, setPublication] = useState<PublicationSummary>();
  const [runs, setRuns] = useState<ZoneRevision[]>([]);
  const [requests, setRequests] = useState<AcquisitionRequest[]>([]);
  const [syncRuns, setSyncRuns] = useState<ZoneSyncRun[]>([]);
  const [query, setQuery] = useState("");
  const [selectedName, setSelectedName] = useState<string>();
  const [comment, setComment] = useState("");
  const [grantExpiry, setGrantExpiry] = useState("");
  const [cancelReason, setCancelReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [hasLoaded, setHasLoaded] = useState(false);

  const request = useCallback(async <T,>(path: string, init?: RequestInit): Promise<T> => {
    const response = await fetchWithOidc(keycloak, `${apiUrl}${path}`, init);
    if (!response.ok) {
      const body = (await response.json().catch(() => ({}))) as { detail?: string };
      throw new Error(body.detail ?? `${response.status} ${response.statusText}`);
    }
    return (await response.json()) as T;
  }, [apiUrl, keycloak]);

  const load = useSerialRefresh(useCallback(async () => {
    setBusy(true);
    setError(undefined);
    onDataRefresh?.({ phase: "LOADING" });
    try {
      const allZones: ZoneItem[] = [];
      for (let offset = 0; offset < 5000; offset += 500) {
        const page = await request<ListResponse<ZoneItem>>(`/zones?limit=500&offset=${offset}`);
        allZones.push(...page.items);
        if (page.items.length < 500) break;
      }
      const [runResult, publicationResult] = await Promise.all([
        request<RunsResponse>("/runs?limit=100"),
        request<PublicationSummary>("/publication"),
      ]);
      const orderedZones = sortZonesForOperator(allZones);
      setZones(orderedZones);
      setRuns(runResult.items);
      setRequests(runResult.acquisition_requests);
      setSyncRuns(runResult.sync_runs ?? []);
      setPublication(publicationResult);
      setHasLoaded(true);
      setSelectedName((current) => orderedZones.some((zone) => zone.zone_name === current)
        ? current
        : orderedZones[0]?.zone_name);
      onDataRefresh?.({ phase: "READY", at: new Date().toISOString() });
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setError(message);
      onDataRefresh?.({ phase: "ERROR", error: message });
    } finally {
      setBusy(false);
    }
  }, [onDataRefresh, request]));

  useEffect(() => {
    void load();
    const interval = window.setInterval(() => void load(), POLL_INTERVAL_MS);
    const events = new EventSource(`${apiUrl}/events`);
    events.addEventListener("state", () => void load());
    return () => {
      window.clearInterval(interval);
      events.close();
    };
  }, [apiUrl, load]);

  const selected = useMemo(
    () => zones.find((zone) => zone.zone_name === selectedName),
    [selectedName, zones],
  );
  const visibleZones = useMemo(() => {
    const normalized = query.trim().toLowerCase().replace(/^\./, "");
    return normalized ? zones.filter((zone) => zone.zone_name.includes(normalized)) : zones;
  }, [query, zones]);
  const grantedZones = visibleZones.filter((zone) => zone.access_grant?.state === "ACTIVE");
  const unavailableZones = visibleZones.filter((zone) => zone.access_grant?.state !== "ACTIVE");
  const zoneGroups = [
    { key: "granted", title: language === "ru" ? "Есть действующее разрешение ICANN CZDS" : "Active ICANN CZDS grant", items: grantedZones },
    { key: "unavailable", title: language === "ru" ? "Разрешение ещё не получено" : "No active grant yet", items: unavailableZones },
  ];
  const selectedRuns = runs.filter((run) => run.zone_name === selectedName);
  const selectedRequests = requests.filter((item) => item.zone_name === selectedName);
  const latestIanaSync = syncRuns.find((run) => run.operation === "IANA_CATALOGUE_SYNC");
  const latestCzdsSync = syncRuns.find((run) => run.operation === "CZDS_ACCESS_SYNC");
  const coverageRows = useMemo(
    () => buildZoneCoverage(zones),
    [zones],
  );
  const coverageSummary = useMemo(
    () => summarizeZoneCoverage(coverageRows),
    [coverageRows],
  );
  const selectedProcessedDomains = selected ? processedZoneDelegationCount(selected) : undefined;
  const processedZoneFileDomains = coverageSummary.processed_zone_file_domains;
  const processedZones = coverageSummary.processed_zones;
  const rootZonesWithoutDomains = Math.max(
    0,
    zones.length - coverageSummary.zones_with_domains,
  );

  useEffect(() => {
    onCoverageChange?.(coverageSummary);
  }, [
    coverageSummary,
    onCoverageChange,
  ]);

  async function mutate(path: string, body?: unknown, method = "POST") {
    setBusy(true);
    setError(undefined);
    try {
      await request(path, {
        method,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      setComment("");
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      setBusy(false);
    }
  }

  const ru = language === "ru";
  if (!hasLoaded) return <section className="panel"><p role="status">{error ? (ru ? "Данные зон ещё не получены." : "Zone data has not loaded.") : (ru ? "Получаем каталог и ревизии зон…" : "Loading zone catalogue and revisions…")}</p>{error && <p className="error" role="alert">{error}</p>}<button disabled={busy} onClick={() => void load()}>{ru ? "Повторить получение" : "Retry loading"}</button></section>;
  return <>
    {error && <div className="error" role="alert">{error}</div>}
    <section className="overview zone-coverage-overview">
      <section className="result-hero">
        <span className="section-kicker">{ru ? "Главный результат" : "Primary result"}</span>
        <strong>{processedZoneFileDomains.toLocaleString()}</strong>
        <h2>{ru ? `доменов найдено и обработано в ${rootZoneCount(processedZones, language)}` : `domains found and processed across ${rootZoneCount(processedZones, language)}`}</h2>
        <p>{ru ? "Итог рассчитан по последнему успешно обработанному ICANN CZDS zone file каждой зоны и не зависит от дальнейшей публикации или передачи." : "The result uses the latest successfully processed ICANN CZDS zone file for each zone and does not depend on subsequent publication or delivery."}</p>
      </section>
      <div className="overview-heading"><div><span className="section-kicker">{ru ? "Покрытие" : "Coverage"}</span><h2>{ru ? "Сколько доменов получено из зон" : "Domains obtained from zones"}</h2><p>{ru ? "Размер текущих зон и подтверждённая Kafka публикация записей показаны отдельно." : "Current zone sizes and Kafka-acknowledged record publication are shown separately."}</p></div></div>
      <div className="coverage-summary zone-owned-summary">
        <section><span>{ru ? "Каталог корневых зон" : "Root-zone catalogue"}</span><strong>{zones.length.toLocaleString()}</strong><p>{ru ? `во всех записан источник IANA · адреса известны в ${coverageSummary.zones_with_domains.toLocaleString()} · без адресов ${rootZonesWithoutDomains.toLocaleString()}` : `all supplied by IANA · addresses known in ${coverageSummary.zones_with_domains.toLocaleString()} · no addresses in ${rootZonesWithoutDomains.toLocaleString()}`}</p></section>
        <section><span>{ru ? "Авторитетные делегации" : "Authoritative delegations"}</span><strong>{processedZoneFileDomains.toLocaleString()}</strong><p>{ru ? `найдены и обработаны в ${processedZones.toLocaleString()} ${processedZones % 10 === 1 && processedZones % 100 !== 11 ? "файле зоны" : "файлах зон"} ICANN CZDS` : `found and processed in ${processedZones.toLocaleString()} ICANN CZDS zone ${processedZones === 1 ? "file" : "files"}`}</p></section>
        <ZonePublicationMetric publication={publication} language={language} />
      </div>
      <aside className="notice">
        <strong>{ru ? "Корневая зона и публичное пространство — не одно и то же" : "A root zone and a public namespace are not the same"}</strong>
        <p>{ru ? "`.uk` входит в каталог IANA, а `co.uk` — подчинённое публичное пространство. Сейчас статистика группирует найденные адреса по корневой зоне `.uk`; отдельное число для `co.uk`, `gov.uk` и подобных пространств появится после подключения версионированного справочника публичных суффиксов. Этот справочник будет только классифицировать уже найденные ссылки и не станет источником доменных адресов." : "`.uk` is in the IANA catalogue, while `co.uk` is a subordinate public namespace. Current statistics group discovered addresses under the `.uk` root zone; separate counts for `co.uk`, `gov.uk`, and similar namespaces require a versioned public-suffix catalogue. That catalogue will only classify already observed links and will not seed domain addresses."}</p>
      </aside>
      <section className="panel coverage-panel">
        <div className="panel-heading"><div><span className="section-kicker">{ru ? "По зонам" : "By zone"}</span><h2>{ru ? "Обработанные zone files" : "Processed zone files"}</h2></div><span className="hint">{coverageRows.length.toLocaleString()} {ru ? "зон с данными" : "zones with data"}</span></div>
        {coverageRows.length === 0 ? <p className="empty">{ru ? "Обработанных ревизий пока нет." : "No processed revisions yet."}</p> : <div className="coverage-table zone-owned-coverage" role="table" aria-label={ru ? "Количество доменов по зонам" : "Domain counts by zone"}>
          <div className="coverage-table-head" role="row"><span role="columnheader">{ru ? "Зона" : "Zone"}</span><span role="columnheader">{ru ? "В последнем обработанном zone file" : "Latest processed zone file"}</span></div>
          {coverageRows.map((item) => <div role="row" key={item.zone_name}><button type="button" className="metric-link" role="cell" onClick={() => (onInspectZone ?? setSelectedName)(item.zone_name)}>.{item.zone_name}</button><button type="button" className="metric-link" role="cell" onClick={() => (onInspectZone ?? setSelectedName)(item.zone_name)}>{item.processed_zone_file_domains.toLocaleString()}</button></div>)}
        </div>}
      </section>
    </section>
    <section className="overview service-activity">
      <h2>{ru ? "Работа Zone Ingestion" : "Zone Ingestion activity"}</h2>
      <p className="hint">{ru ? "Здесь видны последние фоновые обращения к IANA и ICANN CZDS, результат, причина ошибки и время следующей попытки." : "Latest background IANA and ICANN CZDS activity, result, failure reason, and next attempt."}</p>
      <div className="overview-columns">
        {[latestIanaSync, latestCzdsSync].map((run, index) => <section className="panel" key={run?.operation ?? index}>
          <h3>{index === 0 ? "IANA" : "ICANN CZDS"}</h3>
          {!run ? <p className="empty">{ru ? "Запусков ещё не было." : "No runs yet."}</p> : <dl>
            <dt>{ru ? "Состояние" : "State"}</dt><dd>{describeRunState(run.state, language)}</dd>
            <dt>{ru ? "Начат" : "Started"}</dt><dd>{dateTime(run.started_at, language)}</dd>
            <dt>{ru ? "Завершён" : "Completed"}</dt><dd>{dateTime(run.completed_at, language)}</dd>
            <dt>{ru ? "Следующая попытка" : "Next attempt"}</dt><dd className={isScheduledAttemptOverdue(run.next_scheduled_at, run.state) ? "error-inline" : undefined}>{describeNextScheduledAttempt(run.next_scheduled_at, run.state, language)}</dd>
            <dt>{describeSyncResult(run.operation, language)}</dt><dd>{run.result_count?.toLocaleString() ?? "—"}</dd>
            {run.error_code && <><dt>{ru ? "Ошибка" : "Error"}</dt><dd className="error-inline">{run.error_code}</dd></>}
            {run.error_detail && <><dt>{ru ? "Причина" : "Reason"}</dt><dd className="error-inline">{run.error_detail}</dd></>}
          </dl>}
        </section>)}
      </div>
    </section>
    <section className="workspace zone-workspace">
      <aside>
        <input
          aria-label={ru ? "Поиск зоны" : "Search zones"}
          placeholder={ru ? "Найти зону, например com" : "Find a zone, for example com"}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <p className="hint">{ru ? `Каталог IANA: ${zones.length} зон` : `IANA catalogue: ${zones.length} zones`}</p>
        <div className="zone-catalog">
          {zoneGroups.map((group) => group.items.length > 0 && <section className="zone-group" key={group.key}>
            <h3>{group.title} <span>{group.items.length}</span></h3>
            <div className="queue">{group.items.map((zone) => <button
              key={zone.zone_name}
              className={`card ${selectedName === zone.zone_name ? "selected" : ""}`}
              onClick={() => setSelectedName(zone.zone_name)}
            >
              <strong>.{zone.zone_name}</strong>
              <span>{zone.manager_name ?? zone.zone_type ?? "IANA"} · {processedZoneDelegationCount(zone) !== undefined ? `${processedZoneDelegationCount(zone)!.toLocaleString()} ${ru ? "делегаций в обработанном zone file" : "delegations in processed zone file"}` : (ru ? "Количество адресов неизвестно" : "Address count unknown")}</span>
              <i>{describeZoneReason(zone.reason_code, language)}</i>
            </button>)}</div>
          </section>)}
        </div>
      </aside>
      <article>
        {!selected && !busy && <p className="empty">{ru ? "Каталог зон пуст." : "The zone catalogue is empty."}</p>}
        {selected && <>
          <div className="summary">
            <div><label>{ru ? "Зона" : "Zone"}</label><strong>.{selected.zone_name}</strong></div>
            <div><label>{ru ? "Обработка" : "Processing"}</label><strong>{selected.enabled ? (ru ? "включена" : "enabled") : (ru ? "выключена" : "disabled")}</strong></div>
            <div><label>{ru ? "Доступ CZDS" : "CZDS access"}</label><strong>{selected.access_grant?.state ?? (selected.czds_availability?.available ? (ru ? "обнаружен" : "discovered") : (ru ? "нет" : "none"))}</strong></div>
            <div><label>{ru ? "Последняя ревизия" : "Latest revision"}</label><strong>{selected.latest_revision ? describeRunState(selected.latest_revision.state, language) : "—"}</strong></div>
            <div><label>{ru ? "Найдено и обработано" : "Found and processed"}</label><button type="button" className="metric-link metric-value" onClick={() => (onInspectZone ?? setSelectedName)(selected.zone_name)}>{selectedProcessedDomains?.toLocaleString() ?? "—"}</button></div>
            <div><label>{ru ? "Полный объём последнего файла" : "Latest file size"}</label><strong>{selectedProcessedDomains !== undefined ? selectedProcessedDomains.toLocaleString() : (ru ? "неизвестен" : "unknown")}</strong></div>
          </div>
          <h2>.{selected.zone_name}</h2>
          <ZoneLastDownload zone={selected} runs={selectedRuns} language={language} />
          <section className="panel">
            <h3>{ru ? "Доступ и расписание" : "Access and schedule"}</h3>
            <dl>
              <dt>IANA</dt><dd>{selected.delegated ? (ru ? "зона делегирована" : "delegated") : (ru ? "не делегирована" : "not delegated")}</dd>
              <dt>{ru ? "Каталог обновлён" : "Catalogue refreshed"}</dt><dd>{dateTime(selected.catalog_refreshed_at, language)}</dd>
              <dt>{ru ? "Разрешение действительно до" : "Grant expires"}</dt><dd>{dateTime(selected.access_grant?.expires_at, language)}</dd>
              <dt>{ru ? "Статус решения ICANN" : "ICANN decision status"}</dt><dd>{selected.access_grant?.provider_status ?? "—"}</dd>
              <dt>{ru ? "Автопродление ICANN" : "ICANN auto-renewal"}</dt><dd>{selected.access_grant?.provider_auto_renew === undefined ? "—" : selected.access_grant.provider_auto_renew ? (ru ? "включено" : "enabled") : (ru ? "выключено" : "disabled")}</dd>
              <dt>{ru ? "Решение ICANN проверено" : "ICANN decision checked"}</dt><dd>{dateTime(selected.access_grant?.provider_checked_at, language)}</dd>
              <dt>{ru ? "Доступ проверен" : "Access checked"}</dt><dd>{dateTime(selected.czds_availability?.last_checked_at ?? selected.access_grant?.last_verified_at, language)}</dd>
              <dt>{ru ? "Не получать раньше" : "Do not acquire before"}</dt><dd>{dateTime(selected.next_acquisition_not_before, language)}</dd>
              {selected.czds_availability?.available && <><dt>{ru ? "Файл зоны" : "Zone file"}</dt><dd><a href={selected.czds_availability.download_url} target="_blank" rel="noreferrer">{ru ? "официальный endpoint ICANN CZDS" : "official ICANN CZDS endpoint"}</a></dd></>}
              {selected.delegation_url && <><dt>{ru ? "Карточка IANA" : "IANA record"}</dt><dd><a href={selected.delegation_url} target="_blank" rel="noreferrer">{selected.delegation_url}</a></dd></>}
            </dl>
            <div className="actions">
              <button className={selected.enabled ? "danger" : "quiet"} disabled={busy} onClick={() => void mutate(`/zones/${selected.zone_name}/state`, { action: selected.enabled ? "DISABLE" : "ENABLE" })}>{selected.enabled ? (ru ? "Выключить" : "Disable") : (ru ? "Включить" : "Enable")}</button>
              <button className="quiet" disabled={busy} onClick={() => void mutate(`/zones/${selected.zone_name}/refresh-access`, comment ? { comment } : undefined)}>{ru ? "Проверить доступ CZDS" : "Verify CZDS access"}</button>
              <button disabled={busy || Boolean(selected.reason_code)} onClick={() => void mutate(`/zones/${selected.zone_name}/acquisitions`, comment ? { comment } : undefined)}>{ru ? "Получить новую ревизию" : "Acquire new revision"}</button>
            </div>
            <label htmlFor="zone-comment">{ru ? "Комментарий к запросу (необязательно)" : "Request comment (optional)"}</label>
            <textarea id="zone-comment" value={comment} onChange={(event) => setComment(event.target.value)} />
            <details className="technical"><summary>{ru ? "Аварийно зарегистрировать разрешение" : "Register an emergency grant"}</summary><p className="hint">{ru ? "Штатно статус и срок загружаются автоматически из учётной записи ICANN CZDS. Ручной ввод нужен только для временного восстановления при недоступности API решений и не отменяет проверку доступности файла." : "Status and expiry normally come from the ICANN CZDS account automatically. Manual entry is only a temporary recovery mechanism when the decisions API is unavailable and does not bypass zone-file availability checks."}</p><label htmlFor="grant-expiry">{ru ? "Разрешение действительно до" : "Grant expires at"}</label><input id="grant-expiry" type="datetime-local" value={grantExpiry} onChange={(event) => setGrantExpiry(event.target.value)} /><button className="quiet" disabled={busy || !grantExpiry} onClick={() => void mutate(`/zones/${selected.zone_name}/grant`, { expires_at: new Date(grantExpiry).toISOString(), minimum_interval_seconds: 86_400 }, "PUT")}>{ru ? "Сохранить аварийную запись" : "Save emergency grant"}</button></details>
          </section>
          <section className="panel">
            <h3>{ru ? "Запуски" : "Runs"}</h3>
            {selectedRuns.length === 0 && <p className="empty">{ru ? "Ревизий ещё нет." : "No revisions yet."}</p>}
            <div className="run-list">{selectedRuns.map((run) => {
              const active = activeStates.has(run.state);
              const canCancel = ["SCHEDULED", "DOWNLOADING", "NORMALIZING"].includes(run.state);
              return <div key={run.revision_id} className="run-card">
                <div><strong>{describeRunState(run.state, language)}</strong><span>{dateTime(run.updated_at, language)}</span></div>
                <p>{ru ? "Делегаций" : "Delegations"}: {run.delegation_count?.toLocaleString() ?? "—"} · checkpoint {run.next_checkpoint}</p>
                {run.failure_code && <p className="error-inline">{run.failure_code}{run.failure_detail ? `: ${run.failure_detail}` : ""}</p>}
                {run.download_expected_bytes && <p>{ru ? "Загружено" : "Downloaded"}: {(run.downloaded_bytes ?? 0).toLocaleString()} / {run.download_expected_bytes.toLocaleString()} {ru ? "байт" : "bytes"}</p>}
                {run.transient_deleted_at && <p>{ru ? "Временный файл удалён" : "Transient file removed"}: {dateTime(run.transient_deleted_at, language)} · {(run.transient_deleted_bytes ?? 0).toLocaleString()} {ru ? "байт" : "bytes"}</p>}
                {active && <div className="actions">
                  {run.desired_state === "PAUSED"
                    ? <button disabled={busy} onClick={() => void mutate(`/runs/${encodeURIComponent(run.revision_id)}/resume`)}>{ru ? "Продолжить" : "Resume"}</button>
                    : <button className="quiet" disabled={busy} onClick={() => void mutate(`/runs/${encodeURIComponent(run.revision_id)}/pause`)}>{ru ? "Приостановить" : "Pause"}</button>}
                  {canCancel && <button className="danger" disabled={busy || !cancelReason.trim()} onClick={() => void mutate(`/runs/${encodeURIComponent(run.revision_id)}/cancel`, { reason: cancelReason.trim() })}>{ru ? "Отменить" : "Cancel"}</button>}
                </div>}
                {canCancel && <><label htmlFor={`cancel-${run.revision_id}`}>{ru ? "Причина нужна только для отмены" : "Reason is required only for cancellation"}</label><input id={`cancel-${run.revision_id}`} value={cancelReason} onChange={(event) => setCancelReason(event.target.value)} /></>}
                <details className="technical"><summary>{ru ? "Технические сведения" : "Technical details"}</summary><p className="mono">{run.revision_id}</p></details>
              </div>;
            })}</div>
          </section>
          <section className="panel">
            <h3>{ru ? "Команды получения" : "Acquisition requests"}</h3>
            {selectedRequests.length === 0 ? <p className="empty">{ru ? "Ручных команд ещё нет." : "No manual requests yet."}</p> : <div className="run-list">{selectedRequests.map((item) => <div className="run-card" key={item.request_id}><strong>{item.request_kind} · {describeRunState(item.state, language)}</strong><p>{dateTime(item.completed_at ?? item.requested_at, language)}{item.result_code ? ` · ${item.result_code}` : ""}</p></div>)}</div>}
          </section>
        </>}
      </article>
    </section>
  </>;
}
