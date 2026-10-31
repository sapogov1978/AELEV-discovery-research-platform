import { useCallback, useState, useSyncExternalStore } from "react";
import type Keycloak from "keycloak-js";
import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage";
import { ProcessControlPanel } from "@aelev/operator-ui-kit/ProcessControlPanel";
import type { DataRefreshEvent } from "@aelev/operator-ui-kit/dataRefresh";
import { processRoleNames } from "./processRoleNames";
import { ZoneIngestionPanel } from "./ZoneIngestionPanel";
import {
  embedded,
  getPlatformLanguage,
  reportRefresh as reportPlatformRefresh,
  setPlatformLanguage,
  subscribePlatformLanguage,
} from "./platformBridge";

export function App({ keycloak, apiUrl }: { keycloak: Keycloak; apiUrl: string }) {
  const language = useSyncExternalStore(subscribePlatformLanguage, getPlatformLanguage);
  const [state, setState] = useState(false);
  const reportRefresh = useCallback((event: DataRefreshEvent) => {
    reportPlatformRefresh(event.phase, event.phase === "READY" ? event.at : null);
  }, []);
  const ru = language === "ru";
  const header = !embedded && <header className="app-header"><h1>Zone Ingestion</h1><nav className="utility-nav">
      <button onClick={() => setState(false)}>{ru ? "Зоны" : "Zones"}</button>
      <button onClick={() => setState(true)}>{ru ? "Состояние" : "Status"}</button>
      <button onClick={() => setPlatformLanguage(ru ? "en" : "ru")}>{ru ? "EN" : "RU"}</button>
      <button onClick={() => void keycloak.logout({ redirectUri: location.origin })}>{ru ? "Выход" : "Sign out"}</button>
    </nav></header>;
  return <PlatformPage
    title={state ? (ru ? "Состояние загрузки зон" : "Zone ingestion status") : (ru ? "Доменные зоны" : "Domain zones")}
    description={state ? (ru ? "Технические процессы и управление обработкой" : "Technical processes and processing control") : (ru ? "Каталог IANA, разрешения ICANN CZDS и получение ревизий" : "IANA catalogue, ICANN CZDS grants and revisions")}
    header={header}
  >
    {state ? <ProcessControlPanel roleNames={processRoleNames} keycloak={keycloak} apiUrl={apiUrl} language={language} /> : <ZoneIngestionPanel keycloak={keycloak} apiUrl={apiUrl} language={language} onDataRefresh={reportRefresh} />}
  </PlatformPage>;
}
