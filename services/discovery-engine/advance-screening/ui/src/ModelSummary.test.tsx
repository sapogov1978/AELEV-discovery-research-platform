import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { assertModelStatus, ModelDetailsContent, ModelSummary, modelTitle, type ModelStatus } from "./ModelSummary";

const snapshot: ModelStatus = {
  owner: "advance-screening",
  mode: "SERVICE",
  model: {status: "NOT_ADMITTED", blocker: "ASC_COMPUTE_QUALITY_NOT_ADMITTED", info: {
    name: "opaque-provider", version: "sha256:" + "a".repeat(64), bundle_digest: "sha256:" + "a".repeat(64),
    admission_status: "NOT_ADMITTED", quality_admitted: false, capabilities: ["INFERENCE"],
  }},
  provider: {contract: "opaque-provider-v1", task: "SITE_RELEVANCE", capabilities: ["INFERENCE"],
    implementation_in_repository: false, training_managed_by_drp: false},
};

describe("opaque compute summary", () => {
  it("shows no provider implementation identity", () => {
    const html = renderToStaticMarkup(<ModelSummary snapshot={snapshot} stale={false} ru />);
    expect(html).toContain("Непрозрачный поставщик");
    expect(html).toContain("Выпуск не допущен");
    expect(html).not.toContain("Qwen");
    expect(html).not.toContain("LoRA");
  });

  it("validates the closed owner contract", () => {
    expect(assertModelStatus(snapshot)).toBe(snapshot);
    expect(() => assertModelStatus({...snapshot, provider: {...snapshot.provider, implementation_in_repository: true as false}})).toThrow();
  });

  it("shows exact digest and neutral task in details", () => {
    const html = renderToStaticMarkup(<ModelDetailsContent snapshot={snapshot} stale={false} ru />);
    expect(html).toContain("SITE_RELEVANCE");
    expect(html).toContain(snapshot.model.info!.bundle_digest);
    expect(html).toContain("Модель, веса, движок, параметры и обучение принадлежат поставщику");
  });

  it("reports a missing provider honestly", () => {
    const value: ModelStatus = {...snapshot, model: {status: "MISSING", blocker: "ASC_COMPUTE_NOT_CONFIGURED", info: null}};
    const html = renderToStaticMarkup(<ModelSummary snapshot={value} stale={false} ru />);
    expect(html).toContain("Поставщик не подключён");
  });

  it("uses a stable neutral title", () => {
    expect(modelTitle()).toBe("Непрозрачный поставщик");
  });
});
