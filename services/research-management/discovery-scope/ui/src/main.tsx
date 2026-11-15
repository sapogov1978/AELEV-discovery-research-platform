import React from "react";
import ReactDOM from "react-dom/client";
import Keycloak from "keycloak-js";
import "./styles.css";
import "@aelev/operator-ui-kit/presentation.css";
import { App } from "./App";
import { reportRefresh, startPlatformBridge } from "./platformBridge";

function EmbeddedLogin() {
  return <main className="app-shell filter-app aelev-owner-ui"><section className="panel">
    <h2>Вход в приложение</h2>
    <p>Автоматический вход недоступен. Откройте «Область исследования» самостоятельно, затем обновите этот раздел.</p>
    <button onClick={() => window.open(window.location.href, "_blank", "noopener,noreferrer")}>Открыть для входа</button>
  </section></main>;
}

const root = ReactDOM.createRoot(document.getElementById("root")!);
const keycloak = new Keycloak({
  url: import.meta.env.VITE_AELEV_DSC_KEYCLOAK_URL ?? "https://127.0.0.1:18443",
  realm: import.meta.env.VITE_AELEV_DSC_KEYCLOAK_REALM ?? "aelev",
  clientId: import.meta.env.VITE_AELEV_DSC_KEYCLOAK_CLIENT_ID ?? "discovery-scope-ui",
});
const embedded = startPlatformBridge();
root.render(<p className="boot">Подключение приложения…</p>);

void keycloak.init({
  onLoad: embedded ? "check-sso" : "login-required",
  pkceMethod: "S256",
  checkLoginIframe: false,
}).then(authenticated => {
  if (!authenticated && embedded) {
    reportRefresh("ERROR");
    root.render(<EmbeddedLogin />);
    return;
  }
  root.render(<React.StrictMode><App keycloak={keycloak} /></React.StrictMode>);
}).catch(() => {
  reportRefresh("ERROR");
  root.render(<p className="fatal" role="alert">Не удалось войти в приложение. Проверьте Keycloak и настройки клиента.</p>);
});
