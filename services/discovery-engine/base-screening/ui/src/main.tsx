import React from "react";
import ReactDOM from "react-dom/client";
import Keycloak from "keycloak-js";
import { App } from "./App";
import {
  getPlatformLanguage,
  reportRefresh,
  startPlatformBridge,
  subscribePlatformLanguage,
} from "./platformBridge";
import "./App.css";
import "@aelev/operator-ui-kit/presentation.css";

function EmbeddedLogin() {
  const language = React.useSyncExternalStore(subscribePlatformLanguage, getPlatformLanguage);
  const ru = language === "ru";
  return <main className="app-shell aelev-owner-ui"><section className="panel"><h2>{ru ? "Вход в приложение" : "Application sign-in"}</h2><p>{ru ? "Автоматический вход недоступен: общая сессия истекла или браузер запретил её использование. Откройте Base Screening самостоятельно, затем обновите этот раздел." : "Automatic sign-in is unavailable: the shared session expired or the browser refused it. Open Base Screening standalone, then refresh this section."}</p><button onClick={() => window.open(window.location.href, "_blank", "noopener,noreferrer")}>{ru ? "Открыть Base Screening для входа" : "Open Base Screening to sign in"}</button></section></main>;
}

const root = ReactDOM.createRoot(document.getElementById("root")!);
const keycloak = new Keycloak({
  url: import.meta.env.VITE_KEYCLOAK_URL ?? "https://127.0.0.1:18443",
  realm: import.meta.env.VITE_KEYCLOAK_REALM ?? "aelev",
  clientId: import.meta.env.VITE_KEYCLOAK_CLIENT_ID ?? "base-screening-ui",
});
const embedded = startPlatformBridge();
root.render(<p className="boot">Подключение приложения…</p>);

void keycloak.init({ onLoad: embedded ? "check-sso" : "login-required", pkceMethod: "S256", checkLoginIframe: false }).then(authenticated => {
  if (!authenticated && embedded) {
    reportRefresh("ERROR");
    root.render(<EmbeddedLogin />);
    return;
  }
  root.render(<React.StrictMode><App keycloak={keycloak} baseScreeningApiUrl={import.meta.env.VITE_API_URL ?? "/api"} /></React.StrictMode>);
}).catch(() => {
  reportRefresh("ERROR");
  root.render(<p className="fatal" role="alert">Не удалось войти в приложение. Проверьте Keycloak и настройки клиента.</p>);
});
