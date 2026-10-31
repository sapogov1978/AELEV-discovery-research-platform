import { readFileSync } from "node:fs";
import { expect, it } from "vitest";

it("reports refresh only to the Platform UI header without a local indicator", () => {
  const application = readFileSync(new URL("./src/App.tsx", import.meta.url), "utf8");
  expect(application).toContain("reportPlatformRefresh");
  expect(application).not.toContain("DataRefreshIndicator");
  expect(application).not.toContain("module-data-toolbar");
});

it("uses the proven Policy Management OIDC mode and allows only the exact Platform UI parent", () => {
  const application = readFileSync(new URL("./src/main.tsx", import.meta.url), "utf8");
  const nginx = readFileSync(new URL("./nginx.conf", import.meta.url), "utf8");
  expect(application).toContain('onLoad: embedded ? "check-sso" : "login-required"');
  expect(application).not.toContain("trySilentSso");
  expect(nginx).toContain("frame-ancestors __PLATFORM_UI_ORIGIN__");
  expect(nginx).not.toContain("frame-ancestors 'self'");
});

it("gives IANA and ICANN CZDS equal columns with a narrow-screen single-column layout", () => {
  const styles = readFileSync(new URL("./src/ZoneIngestionPanel.css", import.meta.url), "utf8");
  expect(styles).toContain(".service-activity > .overview-columns { grid-template-columns: repeat(2, minmax(0, 1fr)); }");
  expect(styles).toContain("@media (max-width: 800px) { .service-activity > .overview-columns { grid-template-columns: 1fr; } }");
  expect(styles).toContain(".service-activity > .overview-columns > .panel { overflow-wrap: anywhere; }");
});

it("aligns zone cards and search with the page overview gutter without changing other workspaces", () => {
  const styles = readFileSync(new URL("./src/ZoneIngestionPanel.css", import.meta.url), "utf8");
  expect(styles).toContain(".zone-workspace > aside { padding-left: 3vw; }");
});

it("reserves the native scrollbar width next to zone cards even for a short filtered catalogue", () => {
  const styles = readFileSync(new URL("./src/ZoneIngestionPanel.css", import.meta.url), "utf8");
  expect(styles).toContain(".zone-workspace > aside > .zone-catalog { overflow-y: scroll; scrollbar-gutter: stable; }");
});

it("places the six selected-zone metrics in three equal columns while preserving the narrow-screen layout", () => {
  const styles = readFileSync(new URL("./src/ZoneIngestionPanel.css", import.meta.url), "utf8");
  expect(styles).toContain(".zone-workspace > article > .summary { grid-template-columns: repeat(3, minmax(0, 1fr)); }");
  expect(styles).toContain(".zone-workspace > article > .summary > div { overflow-wrap: anywhere; }");
  expect(styles).toContain("@media (max-width: 800px) { .zone-workspace > article > .summary { grid-template-columns: 1fr; } }");
});
