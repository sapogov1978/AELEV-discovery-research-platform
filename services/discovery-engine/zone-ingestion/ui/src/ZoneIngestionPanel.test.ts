import { describe, expect, it, vi } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import type Keycloak from "keycloak-js";
import {
  describeNextScheduledAttempt,
  describeRunState,
  describeSyncResult,
  describeZoneReason,
  fetchWithOidc,
  buildZoneCoverage,
  isScheduledAttemptOverdue,
  processedZoneDelegationCount,
  summarizeZoneCoverage,
  ZonePublicationDetails,
  ZonePublicationMetric,
  sortZonesForOperator,
  ZoneIngestionPanel,
} from "./ZoneIngestionPanel";

describe("zone-ingestion operator presentation", () => {
  const publishedZone = (zone_name: string, count?: number) => ({
    zone_name, delegated: true, enabled: true, catalog_refreshed_at: "2026-10-04T00:15:00Z", summary: "",
    current_revision: { revision_id: `published-${zone_name}`, zone_name, state: "PUBLISHED", desired_state: "RUNNING", delegation_count: count, next_checkpoint: 0, updated_at: "2026-10-04T07:00:00Z" },
  });

  const publication = {
    owner: "zone-ingestion" as const,
    topic: "discovery.domain-delegation-deltas.v1" as const,
    published_domains: 16_877,
    published_zones: 1,
    published_records: 16_886,
    awaiting_publication_records: 2,
    published_batches: 2,
    awaiting_publication_batches: 1,
    measured_at: "2026-10-13T18:00:00Z",
  };

  it.each(["ru", "en"] as const)("keeps %s publication details secondary without expanding the metric card", language => {
    const html = renderToStaticMarkup(React.createElement(ZonePublicationMetric, { publication, language }));
    expect(html).toContain(language === "ru" ? "Опубликовано в Kafka" : "Published to Kafka");
    expect(html).toContain(`<strong>${publication.published_domains.toLocaleString()}</strong>`);
    expect(html).not.toContain(`<strong>${publication.published_records.toLocaleString()}</strong>`);
    expect(html).toContain(language === "ru" ? "доменов в 1 корневой зоне" : "domains across 1 root zone");
    expect(html.match(/aria-haspopup="dialog"/g)).toHaveLength(2);
    expect(html).toContain('class="metric-link zone-transfer-value"');
    expect(html).toContain('class="zone-transfer-details-action"');
    expect(html.indexOf('class="zone-transfer-details-action"')).toBeGreaterThan(html.indexOf("</p>"));
    expect(html).not.toContain("<details>");
    expect(html).not.toContain("<dialog");
    expect(html).not.toContain("<pre>");
    expect(html).not.toContain("Нет данных");
    expect(html).not.toContain("base-screening");
    expect(html).not.toContain("базов");
  });
  it.each(["ru", "en"] as const)("shows the exact publication source in a labelled %s dialog", language => {
    const html = renderToStaticMarkup(React.createElement(ZonePublicationDetails, { publication, language, dialogId: "publication-evidence", onClose: () => {} }));
    expect(html).toContain('<dialog id="publication-evidence"');
    expect(html).toContain('aria-labelledby="publication-evidence-title"');
    expect(html).toContain(language === "ru" ? "Закрыть" : "Close");
    expect(html).toContain("GET /publication");
    expect(html).toContain("discovery.domain-delegation-deltas.v1");
    expect(html).toContain("NAMESERVERS_CHANGED");
    expect(html).toContain(language === "ru" ? "не увеличивают число доменов" : "do not increase the domain count");
  });
  it("shows initial loading rather than fabricated zero counts", () => {
    const html = renderToStaticMarkup(React.createElement(ZoneIngestionPanel, { keycloak: {} as Keycloak, apiUrl: "/api", language: "ru" }));
    expect(html).toContain("Получаем каталог и ревизии зон");
    expect(html).not.toContain("result-hero");
    expect(html).not.toContain("<strong>0</strong>");
  });
  it("keeps zone-file coverage entirely inside Zone Ingestion", () => {
    const rows = buildZoneCoverage([{
        zone_name: "com",
        delegated: true,
        enabled: true,
        catalog_refreshed_at: "2026-09-30T00:15:00Z",
        summary: "",
        current_revision: {
          revision_id: "revision-com",
          zone_name: "com",
          state: "PUBLISHED",
          desired_state: "RUNNING",
          delegation_count: 12_000,
          next_checkpoint: 12_000,
          updated_at: "2026-09-30T07:00:00Z",
        },
      }, {
        zone_name: "org",
        delegated: true,
        enabled: false,
        catalog_refreshed_at: "2026-09-30T00:15:00Z",
        summary: "",
      }]);
    expect(rows).toEqual([
      { zone_name: "com", processed_zone_file_domains: 12_000 },
    ]);
    expect(summarizeZoneCoverage(rows)).toEqual({
      processed_zone_file_domains: 12_000,
      processed_zones: 1,
      zones_with_domains: 1,
    });
  });

  it("counts the latest processed zone file before Kafka publication", () => {
    const gov = {
      zone_name: "gov",
      delegated: true,
      enabled: true,
      catalog_refreshed_at: "2026-10-13T14:00:00Z",
      summary: "",
      latest_revision: {
        revision_id: "zone-revision:gov",
        zone_name: "gov",
        state: "OUTBOX_READY",
        desired_state: "RUNNING",
        delegation_count: 16_877,
        next_checkpoint: 16_877,
        updated_at: "2026-10-13T14:28:50Z",
      },
    };
    expect(processedZoneDelegationCount(gov)).toBe(16_877);
    expect(summarizeZoneCoverage(buildZoneCoverage([gov]))).toMatchObject({
      processed_zone_file_domains: 16_877,
      processed_zones: 1,
    });
  });

  it("keeps the prior processed result while a newer attempt has no count", () => {
    const gov = publishedZone("gov", 16_877);
    expect(processedZoneDelegationCount({
      ...gov,
      latest_revision: {
        revision_id: "zone-revision:next-gov",
        zone_name: "gov",
        state: "DOWNLOADING",
        desired_state: "RUNNING",
        next_checkpoint: 0,
        updated_at: "2026-10-14T07:01:00Z",
      },
    })).toBe(16_877);
  });

  it("lists active ICANN grants first and sorts each group alphabetically", () => {
    const zone = (zone_name: string, active: boolean) => ({
      zone_name,
      delegated: true,
      enabled: true,
      catalog_refreshed_at: "2026-09-27T00:15:00Z",
      summary: "",
      ...(active ? { access_grant: { state: "ACTIVE", expires_at: "2030-01-01T00:00:00Z", minimum_interval_seconds: 86_400 } } : {}),
    });
    expect(sortZonesForOperator([zone("zip", false), zone("com", true), zone("aaa", true), zone("app", false)]).map((item) => item.zone_name)).toEqual(["aaa", "com", "app", "zip"]);
  });

  it("explains access blockers without exposing only a reason code", () => {
    expect(describeZoneReason("NO_ACTIVE_CZDS_GRANT", "ru")).toBe(
      "ICANN CZDS не предоставил доступ к файлу зоны",
    );
    expect(
      describeZoneReason(
        "CZDS_ACCESS_DISCOVERED_GRANT_METADATA_REQUIRED",
        "ru",
      ),
    ).toContain("не вернул действующее решение о доступе");
  });

  it("explains durable run states", () => {
    expect(describeRunState("OUTBOX_READY", "ru")).toBe(
      "изменения готовы к публикации",
    );
    expect(describeRunState("PAUSED", "ru")).toBe("приостановлено");
    expect(describeRunState("EXPIRED", "ru")).toBe(
      "неполная загрузка удалена после смены суток",
    );
    expect(describeRunState("SUCCEEDED", "ru")).toBe("выполнено");
  });

  it("labels synchronization counts by their actual source semantics", () => {
    expect(describeSyncResult("IANA_CATALOGUE_SYNC", "ru")).toBe("Зон в каталоге IANA");
    expect(describeSyncResult("CZDS_ACCESS_SYNC", "ru")).toBe("Зон с доступом ICANN CZDS");
    expect(describeSyncResult("IANA_CATALOGUE_SYNC", "en")).toBe("Zones in the IANA catalogue");
    expect(describeSyncResult("CZDS_ACCESS_SYNC", "en")).toBe("Zones accessible through ICANN CZDS");
  });

  it("refreshes a stale OIDC token once after an authenticated endpoint rejects it", async () => {
    const keycloak = {
      token: "stale-token",
      updateToken: vi.fn(async (minimumValidity: number) => {
        if (minimumValidity === -1) keycloak.token = "fresh-token";
        return true;
      }),
    };
    const fetcher = vi.fn()
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(new Response("{}", { status: 200 }));

    const response = await fetchWithOidc(keycloak, "/api/publication", undefined, fetcher);

    expect(response.status).toBe(200);
    expect(keycloak.updateToken).toHaveBeenNthCalledWith(1, 30);
    expect(keycloak.updateToken).toHaveBeenNthCalledWith(2, -1);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(fetcher.mock.calls[0]?.[1]?.headers).toMatchObject({ Authorization: "Bearer stale-token" });
    expect(fetcher.mock.calls[1]?.[1]?.headers).toMatchObject({ Authorization: "Bearer fresh-token" });
  });

  it("marks a missed scheduler attempt as overdue", () => {
    const now = Date.parse("2026-09-23T11:10:00Z");
    expect(isScheduledAttemptOverdue("2026-09-23T07:00:00Z", "SUCCEEDED", now)).toBe(true);
    expect(describeNextScheduledAttempt("2026-09-23T07:00:00Z", "SUCCEEDED", "ru", now)).toContain("просрочено");
    expect(isScheduledAttemptOverdue("2026-09-24T07:00:00Z", "SUCCEEDED", now)).toBe(false);
  });
});
