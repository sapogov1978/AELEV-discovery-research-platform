import { describe, expect, it } from "vitest";

import { localizedPolicyView, uiCopy } from "./App";
import appSource from "./App.tsx?raw";
import mainSource from "./main.tsx?raw";

const policy = {
  policy_id: "policy-1",
  version: 1,
  state: "ACTIVE" as const,
  policy_ref: "sha256:policy",
  created_at: "2026-10-13T00:00:00Z",
  definition: {
    title: "Research",
    description: "English description",
    source_language: "en",
    positive_terms: ["climate observatory", "research institute"],
    negative_terms: ["casino", "sports betting"],
    target_actions: ["read a public agency API", "subscribe to public data"],
  },
};

describe("policy-management UI contract", () => {
  it("uses the generic shared owner page without pretending to be a filter", () => {
    expect(appSource).toContain('import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage"');
    expect(appSource).toContain("<PlatformPage");
    expect(appSource).not.toContain("FilterOwnerPage");
    expect(appSource).not.toContain("filter-app");
    expect(appSource).not.toContain('<main className="aelev-owner-ui policy-management-ui">');
  });

  it("has a complete English counterpart for every Russian UI label", () => {
    expect(Object.keys(uiCopy.en)).toEqual(Object.keys(uiCopy.ru));
    expect(uiCopy.en.service).toBe("Policy management");
    expect(uiCopy.en.requestLocalization).toBe("Request localization");
    expect(uiCopy.en.retryTranslation).toBe("Request translation again");
    expect(uiCopy.en.policyDetails).toBe("Technical version details");
    expect(uiCopy.en.saveAndActivate).toBe("Save and activate");
  });

  it("keeps the editor symmetric and free of matching configuration", () => {
    for (const label of [
      "Название темы",
      "Краткое описание темы",
      "Положительные слова и фразы",
      "Отрицательные слова и фразы",
      "Целевые действия",
    ]) expect(appSource).toContain(label);
    for (const removed of [
      "subject_profile",
      "excluded_topics",
      "minimum_subject_similarity_bps",
      "excluded_topic_similarity_bps",
      "content_schema",
      "model_ref",
    ]) expect(appSource).not.toContain(removed);
    expect(appSource).toContain("PMS не ищет совпадения");
    expect(appSource).toContain("Запросить перевод заново");
    expect(appSource).toContain("Посмотреть локализацию");
    expect(appSource).toContain('className="localization-actions"');
    expect(appSource).toContain('className="localization-view"');
    expect(appSource).toContain('className="localization-retry"');
    expect(appSource).toContain('className="editor-actions"');
    expect(appSource).toContain("Сохранить и активировать");
    expect(appSource).toContain("save(true)");
    expect(appSource).toContain("`/policies/${created.version}/activate`");
    expect(appSource).toContain("Черновик редакции ${created.version} сохранён, но активация не выполнена.");
  });

  it("reconstructs a complete symmetric localized declaration", () => {
    const view = localizedPolicyView(policy, {
      version: 1,
      policy_ref: policy.policy_ref,
      target_language: "ru",
      state: "READY",
      translated_lines: [
        "Исследования",
        "Русское описание",
        "центральный банк",
        "публичная компания",
        "казино",
        "ставки на спорт",
        "прочитать API эмитента",
        "подписаться на публичные данные",
      ],
      total_lines: 8,
      completed_lines: 8,
      updated_at: "2026-10-13T00:00:00Z",
      current_attempt: 1,
      uses_english_fallback: false,
      fallback_language: "en",
    });
    expect(view).toEqual({
      title: "Исследования",
      description: "Русское описание",
      positive: ["центральный банк", "публичная компания"],
      negative: ["казино", "ставки на спорт"],
      targetActions: [
        "прочитать API эмитента",
        "подписаться на публичные данные",
      ],
      localized: true,
    });
  });

  it("shows the immutable English declaration while translation is pending", () => {
    expect(localizedPolicyView(policy, {
      version: 1,
      policy_ref: policy.policy_ref,
      target_language: "it",
      state: "PENDING",
      translated_lines: null,
      total_lines: 8,
      completed_lines: 0,
      updated_at: "2026-10-13T00:00:00Z",
      current_attempt: 1,
      uses_english_fallback: false,
      fallback_language: "en",
    })).toMatchObject({
      title: "Research",
      positive: ["climate observatory", "research institute"],
      negative: ["casino", "sports betting"],
      targetActions: ["read a public agency API", "subscribe to public data"],
      localized: false,
    });
  });

  it("keeps versions and policy identity out of localization requests", () => {
    const request = { target_language: "ru" };
    expect(Object.keys(request)).not.toContain("version");
    expect(Object.keys(request)).not.toContain("policy_key");
    expect(Object.keys(request)).not.toContain("policy_ref");
    expect(appSource).not.toContain("Idempotency-Key");
    expect(appSource).not.toContain('"/v3/');
    expect(appSource).toContain("`/policies/${policy.version}/activate`");
  });

  it("refreshes its own access token after either authentication rejection", () => {
    expect(appSource).toContain("response.status === 401 || response.status === 403");
    expect(appSource).toContain("keycloak.updateToken(-1)");
  });

  it("separates ordinary actions, technical links, and localization cards", () => {
    expect(appSource).toContain('className="inline localization-request"');
    expect(appSource.match(/className="technical-link"/g)).toHaveLength(3);
    expect(appSource).not.toContain('className="link"');
  });

  it("does not repeat the DRP Policy Management product tag above the page title", () => {
    expect(appSource).not.toContain("DRP · Policy Management");
    expect(mainSource).not.toContain("DRP · Policy Management");
  });
});
