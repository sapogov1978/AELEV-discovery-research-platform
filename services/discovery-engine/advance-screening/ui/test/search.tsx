import { createRoot } from "react-dom/client";
import type Keycloak from "keycloak-js";
import { App } from "../src/App";
import "@aelev/operator-ui-kit/presentation.css";
import "../src/App.css";
const keycloak = {token: "browser-fixture", updateToken: async () => true} as unknown as Keycloak;
createRoot(document.getElementById("root")!).render(<App keycloak={keycloak} />);
