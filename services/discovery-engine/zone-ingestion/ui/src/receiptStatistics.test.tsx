import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { ZonePublicationMetric, type PublicationSummary } from "./ZoneIngestionPanel";

const publication: PublicationSummary = {
  owner: "zone-ingestion",
  topic: "discovery.domain-delegation-deltas.v1",
  published_domains: 49_991,
  published_zones: 2,
  published_records: 50_000,
  awaiting_publication_records: 2,
  published_batches: 5,
  awaiting_publication_batches: 1,
  measured_at: "2026-10-13T18:00:00Z",
};

describe("Kafka publication statistics", () => {
  it("shows Kafka acknowledgements without inventing a downstream recipient", () => {
    const html = renderToStaticMarkup(<ZonePublicationMetric publication={publication} language="ru" />);
    expect(html).toContain(`<strong>${(49991).toLocaleString()}</strong>`);
    expect(html).not.toContain(`<strong>${(50000).toLocaleString()}</strong>`);
    expect(html).toContain("Опубликовано в Kafka");
    expect(html).toContain("доменов в 2 корневых зонах");
    expect(html).not.toContain("base-screening");
    expect(html).not.toContain("базов");
    expect(html).not.toContain("<pre");
  });
  it("does not replace an unavailable publication snapshot with zero", () => {
    const html = renderToStaticMarkup(<ZonePublicationMetric language="ru" />);
    expect(html).toContain("<strong>—</strong>");
    expect(html).toContain("число зон пока неизвестно");
  });
});
