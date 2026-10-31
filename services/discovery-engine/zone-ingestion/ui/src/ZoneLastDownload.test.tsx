import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { ZoneItem } from "./ZoneIngestionPanel";
import { lastDownloadedRevision, ZoneLastDownload } from "./ZoneLastDownload";

const current = { revision_id: "published-gov", zone_name: "gov", state: "PUBLISHED", desired_state: "RUNNING",
  provider_acquired_at: "2026-10-06T07:02:03Z", updated_at: "2026-10-06T09:45:00Z", next_checkpoint: 0 };
const zone: ZoneItem = { zone_name: "gov", delegated: true, enabled: true, summary: "", catalog_refreshed_at: "2026-10-07T00:15:00Z",
  reason_code: "CZDS_MINIMUM_INTERVAL_ACTIVE", current_revision: current };

describe("last successful zone download", () => {
  it.each(["ru", "en"] as const)("shows acquisition time, not update or publication time, in %s", language => {
    const html = renderToStaticMarkup(<ZoneLastDownload zone={zone} language={language} />);
    expect(html).toContain('dateTime="2026-10-06T07:02:03Z"');
    expect(html).toContain(language === "ru" ? "Последняя успешная загрузка файла" : "Last successful file download");
    expect(html).not.toContain("09:45");
    expect(html).not.toContain("интервал");
    expect(html).not.toContain("CZDS_MINIMUM_INTERVAL_ACTIVE");
    expect(html).toContain('aria-haspopup="dialog"');
  });
  it("keeps the successful download when a later attempt failed or is still downloading", () => {
    const latest = { ...current, revision_id: "failed-gov", state: "FAILED", provider_acquired_at: undefined,
      updated_at: "2026-10-07T12:00:00Z" };
    expect(lastDownloadedRevision({ ...zone, latest_revision: latest })).toEqual(current);
  });
  it("uses the most recent completed download and makes pending publication explicit", () => {
    const latest = { ...current, revision_id: "new-gov", state: "COMMITTED", provider_acquired_at: "2026-10-07T07:01:00Z" };
    expect(lastDownloadedRevision({ ...zone, latest_revision: latest })).toEqual(latest);
    const html = renderToStaticMarkup(<ZoneLastDownload zone={{ ...zone, latest_revision: latest }} language="ru" />);
    expect(html).toContain("Новый файл ещё не опубликован");
  });
  it("considers recorded runs without mixing zones or falling back to invented times", () => {
    const recent = { ...current, revision_id: "recent-gov", provider_acquired_at: "2026-10-07T07:01:00Z" };
    expect(lastDownloadedRevision(zone, [{ ...recent, zone_name: "org" }, { ...recent, provider_acquired_at: "invalid" }, recent])).toEqual(recent);
    const missing = { ...zone, current_revision: { ...current, provider_acquired_at: undefined } };
    expect(lastDownloadedRevision(missing)).toBeUndefined();
    expect(renderToStaticMarkup(<ZoneLastDownload zone={missing} language="ru" />)).toContain("Успешная загрузка файла ещё не зафиксирована");
  });
  it("does not claim a previous file exists during the first acquisition", () => {
    const html = renderToStaticMarkup(<ZoneLastDownload zone={{ ...zone, current_revision: undefined, latest_revision: { ...current, state: "COMMITTED" } }} language="ru" />);
    expect(html).toContain("Используемого опубликованного файла пока нет");
    expect(html).not.toContain("используется предыдущий");
  });
});
