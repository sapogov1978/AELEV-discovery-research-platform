import { createRoot } from "react-dom/client";
import type Keycloak from "keycloak-js";
import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage";
import { ComputeRequestJournal } from "../src/ComputeRequestJournal";
import "@aelev/operator-ui-kit/presentation.css";
import "../src/styles.css";

const keycloak = {token: "browser-fixture", updateToken: async () => true} as unknown as Keycloak;
createRoot(document.getElementById("root")!).render(<PlatformPage mode="filter" title="Проверка владельческого журнала" description="Изолированная проверка UI-контракта">
  <ComputeRequestJournal keycloak={keycloak}
    onApplied={() => { document.body.dataset.applied = String(Number(document.body.dataset.applied || 0) + 1); }} />
</PlatformPage>);
