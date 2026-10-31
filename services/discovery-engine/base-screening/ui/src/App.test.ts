import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  apiErrorMessage,
  formatCompactNumber,
  formatEta,
  frontierPath,
  overviewCounters,
  paginationState,
  ProcessingBreakdown,
} from "./App";
import appSource from "./App.tsx?raw";
import { processRoleNames } from "./processRoleNames";

describe("base-screening overview", () => {
  it("uses the shared filter-owner page frame", () => {
    expect(appSource).toContain('import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage"');
    expect(appSource).toContain('<PlatformPage layout="filter"');
    expect(appSource).not.toContain('<main className="app-shell filter-app aelev-owner-ui">');
  });

  it("shows the exact hourly sum of rejected and forwarded pages", () => {
    const progress = {
      rejected_last_hour: 121,
      forwarded_last_hour: 116,
      rejected_last_24_hours: 150,
      forwarded_last_24_hours: 200,
    };
    expect(renderToStaticMarkup(createElement(ProcessingBreakdown, {
      progress, language: "ru",
    }))).toContain("За час: отсеяно 121 + передано 116 = 237");
    expect(renderToStaticMarkup(createElement(ProcessingBreakdown, {
      progress, language: "en",
    }))).toContain("Last hour: rejected 121 + forwarded 116 = 237");
  });

  it("does not invent an hourly breakdown before the data arrives", () => {
    expect(renderToStaticMarkup(createElement(ProcessingBreakdown, {
      progress: undefined, language: "ru",
    }))).toBe("");
  });

  it("names snapshot recovery by its actual Base Screening purpose", () => {
    expect(processRoleNames["snapshot-recovery"]).toBe(
      "Восстановление полного состава зон в Base Screening",
    );
  });

  it("keeps frontier and localization counters independent", () => {
    const counters = overviewCounters({
      summary: "ok",
      accepted_events: 1,
      quarantined_events: 0,
      active_delegations: 1,
      removed_delegations: 0,
      frontier_by_state: { DISCOVERED: 3, SKIP: 2 },
      frontier_by_route: { incoming: 3, forwarded: 5, rejected: 2 },
      localizations_by_state: { READY: 4, PENDING: 2, FAILED: 1 },
      localization_oldest_open_seconds: 10,
      pending_outbox: 1,
      pending_transfers: 1,
      snapshots: 5,
      queue: {
        depth: 3,
        processing_active: false,
        observed_at: "2026-10-14T20:00:00Z",
      },
      triage_progress: {
        completed_domains: 48,
        completed_last_hour: 7,
        completed_last_24_hours: 24,
        last_completed_at: "2026-10-14T19:59:00Z",
      },
      processing_progress: {
        forwarded_last_hour: 116,
        rejected_last_hour: 121,
        forwarded_last_24_hours: 20,
        rejected_last_24_hours: 4,
      },
    });
    expect(counters).toEqual({
      queueDepth: 3,
      localizationOpen: 3,
      completedLastHour: 237,
      hourlyThroughput: 1,
      etaHours: 3,
      processingActive: false,
    });
    expect(appSource).toContain("Обработано за последний час");
    expect(appSource).toContain("включая ручные решения и технические результаты");
  });

  it("does not present missing overview data as zero", () => {
    expect(overviewCounters(undefined)).toEqual({
      queueDepth: undefined,
      localizationOpen: undefined,
      completedLastHour: undefined,
      hourlyThroughput: undefined,
      etaHours: undefined,
      processingActive: undefined,
    });
  });

  it("keeps terminal frontier states out of the queue on an older API", () => {
    const counters = overviewCounters({
      summary: "ok",
      accepted_events: 1,
      quarantined_events: 0,
      active_delegations: 5,
      removed_delegations: 0,
      frontier_by_state: { DISCOVERED: 2, RECHECK: 1, SKIP: 4, EXPANDED: 3 },
      localizations_by_state: {},
      localization_oldest_open_seconds: 0,
      pending_outbox: 0,
      pending_transfers: 0,
      snapshots: 0,
    });
    expect(counters.queueDepth).toBe(3);
  });

  it("formats queue ETA without turning missing throughput into zero", () => {
    expect(formatEta(undefined, "ru")).toBe("Нет данных");
    expect(formatEta(0, "ru")).toBe("Очередь обработана");
    expect(formatEta(25, "ru")).toBe("2 дн");
    expect(appSource).toContain(
      '<strong className="metric-value"><EtaMetricValue',
    );
  });

  it("keeps two decimal places available in shortened bubble values", () => {
    expect(formatCompactNumber(999, "ru")).toBe("999");
    expect(formatCompactNumber(1_688, "ru")).toBe("1,69 тыс.");
    expect(formatCompactNumber(16_888, "ru")).toBe("16,89 тыс.");
    expect(formatCompactNumber(16_888_000, "ru")).toBe("16,89 млн");
    expect(formatCompactNumber(16_888, "en")).toBe("16.89K");
    expect(formatCompactNumber(undefined, "ru")).toBe("—");
    expect(appSource).toContain('className="metric-unit"');
    expect(appSource).toContain("overview?.active_delegations");
    expect(appSource).toContain('acceptedFromZones: "Принято от зон"');
  });

  it("renders FastAPI validation details instead of object coercion", () => {
    expect(apiErrorMessage(422, "Unprocessable Entity", "/frontier/items", {
      detail: [
        {
          type: "literal_error",
          loc: ["query", "scope"],
          msg: "Input should be 'all', 'forwarded', 'rejected' or 'incoming'",
          input: "new",
        },
      ],
    })).toBe(
      "HTTP 422 Unprocessable Entity — GET /frontier/items: "
      + "query.scope: Input should be 'all', 'forwarded', 'rejected' or 'incoming'",
    );
  });

  it("keeps the HTTP request visible when an error has no readable detail", () => {
    expect(apiErrorMessage(503, "Service Unavailable", "/overview", {
      detail: {},
    })).toBe("HTTP 503 Service Unavailable — GET /overview");
  });

  it("builds an encoded server-side frontier search", () => {
    expect(frontierPath("incoming", "  example.com/path?q=one two  ")).toBe(
      "/frontier/items?scope=incoming&limit=25&offset=0&search=example.com%2Fpath%3Fq%3Done+two",
    );
    expect(frontierPath("rejected", "   ", 50)).toBe(
      "/frontier/items?scope=rejected&limit=25&offset=50",
    );
    expect(frontierPath("forwarded", "loveland")).toBe(
      "/frontier/items?scope=forwarded&limit=25&offset=0&search=loveland",
    );
  });

  it("calculates stable pagination boundaries", () => {
    expect(paginationState(16_883, 25, 25)).toEqual({
      currentPage: 2,
      pageCount: 676,
      canPrevious: true,
      canNext: true,
    });
    expect(paginationState(12, 0, 25)).toEqual({
      currentPage: 1,
      pageCount: 1,
      canPrevious: false,
      canNext: false,
    });
  });

  it("represents the selected list independently of DOM focus", () => {
    expect(appSource).toContain('aria-pressed={scope === "incoming"}');
    expect(appSource).toContain('aria-pressed={scope === "forwarded"}');
    expect(appSource).toContain('aria-pressed={scope === "rejected"}');
    expect(appSource).toContain('className={scope === "incoming" ? "active" : ""}');
    expect(appSource).toContain('className={scope === "forwarded" ? "active" : ""}');
    expect(appSource).toContain('className={scope === "rejected" ? "active" : ""}');
  });

  it("renders the same operator decisions inside every queue card", () => {
    const card = appSource.slice(
      appSource.indexOf("{frontier.map((item)"),
      appSource.indexOf("{!loading && frontier.length"),
    );
    expect(card).toContain('void decide(item, "ACCEPT")');
    expect(card).toContain('void decide(item, "REJECT")');
    expect(card).toContain("item.operator_accept_ready");
    expect(card).toContain("item.operator_reject_ready");
    expect(appSource).toContain("Соответствует — передать дальше");
    expect(appSource).toContain("Не соответствует — отсеять");
    expect(appSource).toContain("Переданные");
    expect(card).toContain("item.route_explanation");
    expect(card).toContain("item.last_reason_explanation");
  });

  it("uses the owner decision endpoint without a technical command key", () => {
    const decision = appSource.slice(
      appSource.indexOf("const decide"),
      appSource.indexOf("const triageProcess"),
    );
    expect(decision).toContain("/decision`");
    expect(decision).not.toContain("Idempotency-Key");
    expect(decision).toContain('method: "POST"');
    expect(decision).toContain('JSON.stringify({ action, comment: "" })');
    expect(decision).not.toContain("rationale");
  });

  it("uses the audited triage process command for the inline queue toggle", () => {
    const toggle = appSource.slice(
      appSource.indexOf("const toggleProcessing"),
      appSource.indexOf("useEffect(() =>", appSource.indexOf("const toggleProcessing")),
    );
    expect(appSource).toContain('request<ProcessOverview>("/processes", {signal})');
    expect(appSource).toContain('"/processes/triage/commands"');
    expect(appSource).toContain('processingDesired ? "PAUSE" : "RESUME"');
    expect(appSource).toContain("expected_revision: triageProcess.revision");
    expect(toggle).not.toContain("Idempotency-Key");
    expect(appSource).toContain('className="processing-state-indicator"');
    expect(appSource).toContain('aria-hidden="true"');
    expect(appSource).toContain("Обработка включается");
    expect(appSource).toContain("Обработка выключается");
  });

  it("does not repeat the Base Screening product tag above the page title", () => {
    expect(appSource).not.toContain('<span className="section-kicker">BASE SCREENING</span>');
  });

  it("marks the six primary metrics for a three-column layout", () => {
    expect(appSource).toContain('<section className="summary queue-summary"');
  });
});
