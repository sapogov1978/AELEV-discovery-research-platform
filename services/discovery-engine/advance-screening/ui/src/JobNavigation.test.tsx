import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { JobCategories, JobHistoryFilter } from "./JobNavigation";
import type { Scope } from "./preview";

const filter = (scope: Scope, ru = true) => renderToStaticMarkup(<JobHistoryFilter scope={scope} ru={ru} onChange={() => {}} />);
const tabs = (scope: Scope) => renderToStaticMarkup(<JobCategories scope={scope} ru onChange={() => {}} />);

describe("category-specific job history", () => {
  it.each<Scope>(["queue", "accepted"])("does not offer history in %s", scope => {
    expect(filter(scope)).toBe("");
    expect(tabs(scope).match(/aria-pressed="true"/g)).toHaveLength(1);
  });
  it.each<Scope>(["operator", "uncertain"])("keeps %s within operator navigation", scope => {
    const html = filter(scope);
    expect(html).toContain('value="' + scope + '" selected=""');
    expect(html.match(/<option /g)).toHaveLength(2);
    expect(html).not.toContain('value="all"');
    expect(html).not.toContain('value="failed"');
    expect(tabs(scope)).toContain('aria-pressed="true">Решения оператора');
    if (scope === "uncertain") expect(html).toContain("не решения человека");
  });
  it.each<Scope>(["rejected", "failed", "cancelled", "other"])("keeps %s in a clearly separate rejection/history selection", scope => {
    const html = filter(scope);
    expect(html).toContain('value="' + scope + '" selected=""');
    expect(html.match(/<option /g)).toHaveLength(4);
    expect(html).not.toContain('value="all"');
    expect(html).not.toContain('value="uncertain"');
    expect(tabs(scope)).toContain('aria-pressed="true">Отсеяно');
    if (scope !== "rejected") expect(html).toContain("не означают тематический отсев сайта");
  });
  it("provides English labels and keeps global all-jobs out of contextual navigation", () => {
    expect(filter("operator", false)).toContain("Awaiting operator decisions");
    expect(filter("failed", false)).toContain("not thematic site rejections");
    expect(filter("all")).toBe("");
  });
});
