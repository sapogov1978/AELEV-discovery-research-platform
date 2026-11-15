import { useCallback, useEffect, useState } from "react";
import type Keycloak from "keycloak-js";
import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage";
import { REFRESH_POLL_SECONDS, reportRefresh } from "./platformBridge";

type Mode = "INTERNET" | "USER_LIST" | "INTERNET_AND_USER_LIST";
export type Scope = { owner: "discovery-scope"; revision: number; mode: Mode; list_version: number;
  list_digest: string; updated_at: string; entry_count: number; delivered_entries: number; unpublished_events: number;
  entries: Array<{ entry_id: string; target_url?: string; site_url: string }> };
export type AuthorizedRequest = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

const labels: Record<Mode, { title: string; detail: string }> = {
  INTERNET: { title: "Весь интернет", detail: "В Глубокий скрининг поступают домены, принятые Продвинутым отсевом." },
  USER_LIST: { title: "Только пользовательский список", detail: "Обрабатываются только явно указанные цели исследования." },
  INTERNET_AND_USER_LIST: { title: "Весь интернет и пользовательский список", detail: "Точная цель из списка имеет приоритет и перекрывает решения моделей, политик и операторов предыдущих стадий только для самой себя." },
};

export function normalizeDomainLine(value: string, line: number): string {
  const raw = value.trim();
  const candidate = raw.includes("://") ? raw : `https://${raw}`;
  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new Error(`Строка ${line}: не удалось распознать адрес сайта`);
  }
  if (!(["http:", "https:"] as string[]).includes(parsed.protocol) || parsed.username || parsed.password) {
    throw new Error(`Строка ${line}: разрешены только публичные HTTP/HTTPS-адреса без credentials`);
  }
  if (parsed.search || parsed.hash) throw new Error(`Строка ${line}: параметры запроса и фрагмент не входят в цель исследования`);
  return `${parsed.protocol}//${parsed.host}${parsed.pathname || "/"}`;
}

export function normalizeDomainLines(value: string): string[] {
  const normalized = value.split(/\r?\n/).map((item, index) => ({ value: item.trim(), line: index + 1 }))
    .filter(item => item.value).map(item => normalizeDomainLine(item.value, item.line));
  return [...new Set(normalized)];
}

export function refreshTimestamp(now: number = Date.now()): string {
  return new Date(now).toISOString();
}

export async function authorizedFetch(
  keycloak: Keycloak,
  input: RequestInfo | URL,
  init: RequestInit = {},
): Promise<Response> {
  const send = async (minimumValidity: number) => {
    await keycloak.updateToken(minimumValidity);
    if (!keycloak.token) throw new Error("DSC_UI_TOKEN_REQUIRED");
    const headers = new Headers(init.headers);
    headers.set("Authorization", `Bearer ${keycloak.token}`);
    return fetch(input, { ...init, headers });
  };
  const response = await send(30);
  return response.status === 401 || response.status === 403 ? send(-1) : response;
}

export function ScopeEditor({ initial, onSaved, request = fetch }: {
  initial: Scope; onSaved: () => void; request?: AuthorizedRequest;
}) {
  const [mode, setMode] = useState<Mode>(initial.mode);
  const [domains, setDomains] = useState(initial.entries.map(entry => entry.target_url ?? entry.site_url).join("\n"));
  const [rationale, setRationale] = useState("Изменение области исследования оператором");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async () => {
    setBusy(true); setError("");
    try {
      const normalizedDomains = normalizeDomainLines(domains);
      const response = await request("/api/scope", { method: "PUT", cache: "no-store",
        signal: AbortSignal.timeout(15000),
        headers: { "Content-Type": "application/json", "X-AELEV-Command-Id": crypto.randomUUID() },
        body: JSON.stringify({ mode, targets: normalizedDomains,
          expected_revision: initial.revision, rationale }) });
      const body = await response.json() as { error?: string };
      if (!response.ok) throw new Error(body.error ?? `HTTP ${response.status}`);
      onSaved(); setBusy(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Настройка не сохранена"); setBusy(false);
    }
  };
  return <section className="panel"><h2>Режим работы</h2>
    <fieldset className="modes" disabled={busy}>{(Object.keys(labels) as Mode[]).map(value => <label key={value}>
      <input type="radio" name="mode" checked={mode === value} onChange={() => setMode(value)} />
      <span><strong>{labels[value].title}</strong><small>{labels[value].detail}</small></span></label>)}</fieldset>
    <label className="field"><span>Цели исследования, по одной в строке</span><textarea value={domains} disabled={busy}
      placeholder={"example.com\nhttps://t.me/world_science_news"} onChange={event => setDomains(event.target.value)} /></label>
    <p className="hint">Можно указать весь сайт или точный адрес пространства внутри общей платформы. Путь сохраняется: t.me и t.me/world_science_news — разные цели. Адрес без схемы получает HTTPS; параметры запроса, фрагменты, credentials и IP-адреса отклоняются.</p>
    <label className="field"><span>Основание изменения</span><input required maxLength={1000} value={rationale} disabled={busy} onChange={event => setRationale(event.target.value)} /></label>
    {error && <p className="error" role="alert">{error}</p>}
    <button type="button" disabled={busy || !rationale.trim()} onClick={() => void submit()}>{busy ? "Сохранение…" : "Сохранить настройку"}</button>
  </section>;
}

export function ScopeSummary({ scope }: { scope: Scope }) {
  return <section className="summary scope-summary" aria-label="Текущее состояние">
    <div className="metric"><span>Текущий режим</span><strong>{labels[scope.mode].title}</strong></div>
    <div className="metric"><span>Целей в списке</span><strong>{scope.entry_count.toLocaleString("ru-RU")}</strong></div>
    <div className="metric"><span>Передано далее</span><strong>{scope.delivered_entries.toLocaleString("ru-RU")}</strong></div>
  </section>;
}

export function App({ keycloak }: { keycloak: Keycloak }) {
  const [scope, setScope] = useState<Scope | null>(null);
  const [error, setError] = useState("");
  const request = useCallback<AuthorizedRequest>(
    (input, init) => authorizedFetch(keycloak, input, init),
    [keycloak],
  );
  const load = useCallback(async () => {
    reportRefresh("LOADING");
    try {
      const response = await request("/api/scope", { cache: "no-store", signal: AbortSignal.timeout(5000) });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const value = await response.json() as Scope;
      if (value.owner !== "discovery-scope") throw new Error("DSC_OWNER_INVALID");
      setScope(value); setError(""); reportRefresh("READY", refreshTimestamp());
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Ошибка обновления"); reportRefresh("ERROR"); }
  }, [request]);
  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    const poll = async () => {
      await load();
      if (!stopped) timer = window.setTimeout(() => void poll(), REFRESH_POLL_SECONDS * 1000);
    };
    void poll();
    return () => {
      stopped = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [load]);
  return <PlatformPage layout="filter" className="scope-app" title="Область исследования"
    description="Определяет, какие сайты и точные пространства Глубокий скрининг получает для дальнейшего исследования.">
    {error && <p className="error" role="alert">Не удалось обновить состояние: {error}</p>}
    {scope ? <><ScopeSummary scope={scope} /><ScopeEditor key={scope.revision} initial={scope} request={request} onSaved={() => void load()} />
      <footer>Редакция {scope.revision} · версия списка {scope.list_version} · {new Date(scope.updated_at).toLocaleString("ru-RU")}</footer></> : <p className="empty">Данные ещё не получены</p>}
  </PlatformPage>;
}
