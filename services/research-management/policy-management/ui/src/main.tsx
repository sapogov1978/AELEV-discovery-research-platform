import React from "react";
import ReactDOM from "react-dom/client";
import Keycloak from "keycloak-js";
import { App } from "./App";
import { getPlatformLanguage, startPlatformBridge, subscribePlatformLanguage } from "./platformBridge";
import "./styles.css";
import "@aelev/operator-ui-kit/presentation.css";

function EmbeddedLogin() {
  const language = React.useSyncExternalStore(subscribePlatformLanguage, getPlatformLanguage);
  const ru = language === "ru";
  return <main className="aelev-owner-ui embedded-login"><section className="panel"><h1>{ru ? "Управление политикой" : "Policy management"}</h1><p>{ru ? "Войдите в самостоятельном окне PMS, затем обновите этот раздел платформы. Оболочка не передаёт свой токен сервису." : "Sign in through the standalone PMS window, then refresh this platform section. The shell does not pass its token to the service."}</p><button onClick={() => window.open(window.location.href, "_blank", "noopener,noreferrer")}>{ru ? "Открыть PMS для входа" : "Open PMS to sign in"}</button></section></main>;
}

function LoginFailure({ error }: { error: unknown }) {
  const language = React.useSyncExternalStore(subscribePlatformLanguage, getPlatformLanguage);
  return <main className="aelev-owner-ui embedded-login"><section className="panel"><h1>{language === "ru" ? "Не удалось выполнить вход" : "Sign-in failed"}</h1><p>{String(error)}</p></section></main>;
}

const issuer = new URL(import.meta.env.VITE_KEYCLOAK_URL ?? "http://127.0.0.1:18080/realms/aelev");
const marker = "/realms/";
const offset = issuer.pathname.indexOf(marker);
if (offset < 0) throw new Error("VITE_KEYCLOAK_URL must contain /realms/{realm}");
const keycloak = new Keycloak({
  url: issuer.origin + issuer.pathname.slice(0, offset),
  realm: issuer.pathname.slice(offset + marker.length).split("/")[0],
  clientId: import.meta.env.VITE_KEYCLOAK_CLIENT_ID ?? "policy-management-ui",
});

const embedded = startPlatformBridge();
const root = ReactDOM.createRoot(document.getElementById("root")!);

void keycloak.init({ onLoad: embedded ? "check-sso" : "login-required", pkceMethod: "S256", checkLoginIframe: false }).then(authenticated => {
  if (!authenticated && embedded) {
    root.render(<EmbeddedLogin />);
    return;
  }
  root.render(<React.StrictMode><App keycloak={keycloak} /></React.StrictMode>);
}).catch(error => {
  root.render(<LoginFailure error={error} />);
});
