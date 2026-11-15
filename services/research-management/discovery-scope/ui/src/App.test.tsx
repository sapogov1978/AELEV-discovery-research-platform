import { renderToStaticMarkup } from "react-dom/server";
import type Keycloak from "keycloak-js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App, authorizedFetch, normalizeDomainLine, normalizeDomainLines, refreshTimestamp, ScopeEditor, ScopeSummary, type Scope } from "./App";
import styles from "./styles.css?raw";

const identity = {
  token: "scope-token",
  updateToken: vi.fn().mockResolvedValue(false),
} as unknown as Keycloak;

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Discovery Scope editor", () => {
  it("preserves an exact path as the research target", () => {
    expect(normalizeDomainLine("https://www.bybit.com/en/", 1)).toBe("https://www.bybit.com/en/");
    expect(normalizeDomainLine("https://t.me/world_science_news", 2)).toBe("https://t.me/world_science_news");
  });

  it("identifies the invalid input line", () => {
    expect(() => normalizeDomainLine("not a domain", 4)).toThrow("Строка 4");
  });

  it("removes only duplicate exact targets before saving", () => {
    expect(normalizeDomainLines([
      "https://www.bybit.com/en/",
      "https://www.bybit.com/trade",
      "www.binance.com/en",
      "https://www.binance.com/en",
    ].join("\n"))).toEqual(["https://www.bybit.com/en/", "https://www.bybit.com/trade", "https://www.binance.com/en"]);
  });

  it("reports the response time rather than the older domain-update time", () => {
    expect(refreshTimestamp(Date.parse("2026-10-28T22:52:00.123Z"))).toBe("2026-10-28T22:52:00.123Z");
  });

  it("shows all three modes and the explicit override meaning", () => {
    const scope: Scope = { owner: "discovery-scope", revision: 1,
      mode: "INTERNET", list_version: 1, list_digest: "sha256:test", updated_at: "2026-10-28T00:00:00Z",
      entry_count: 2, delivered_entries: 2, unpublished_events: 0, entries: [] };
    const html = renderToStaticMarkup(<ScopeEditor initial={scope} onSaved={() => undefined} />);
    expect(html).toContain("Весь интернет");
    expect(html).toContain("Только пользовательский список");
    expect(html).toContain("перекрывает решения моделей, политик и операторов");
    expect(html).toContain("только для самой себя");
    const summary = renderToStaticMarkup(<ScopeSummary scope={scope} />);
    expect(summary).toContain("Передано далее");
    expect(summary).not.toContain("Ожидают публикации");
  });

  it("uses the shared filter page spacing and control primitives", () => {
    const html = renderToStaticMarkup(<App keycloak={identity} />);
    expect(html).toContain('class="app-shell filter-app aelev-owner-ui scope-app"');
    expect(html).toContain('class="filter-content"');
    expect(html.indexOf('class="page-intro"')).toBeLessThan(html.indexOf('class="filter-content"'));
    expect(styles).not.toMatch(/(?:^|\n)\s*\.scope-app\s*\{/);
    expect(styles).not.toMatch(/(?:^|\n)\s*button\s*\{/);
    expect(styles).not.toMatch(/(?:^|\n)\s*(?::root|body)\s*\{/);
  });

  it("refreshes the owner token and retries one authorization failure", async () => {
    const keycloak = {
      token: "first-token",
      updateToken: vi.fn().mockImplementation(async (minimumValidity: number) => {
        if (minimumValidity === -1) keycloak.token = "fresh-token";
        return minimumValidity === -1;
      }),
    } as unknown as Keycloak;
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(new Response(null, { status: 200 }));

    const response = await authorizedFetch(keycloak, "/api/scope");

    expect(response.status).toBe(200);
    expect(keycloak.updateToken).toHaveBeenNthCalledWith(1, 30);
    expect(keycloak.updateToken).toHaveBeenNthCalledWith(2, -1);
    expect((fetchMock.mock.calls[1][1]?.headers as Headers).get("Authorization"))
      .toBe("Bearer fresh-token");
  });
});
