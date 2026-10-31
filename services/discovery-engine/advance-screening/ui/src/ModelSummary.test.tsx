import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type Keycloak from "keycloak-js";
import { assertModelStatus, ModelDetailsContent, ModelSummary, modelTitle, standRoutingDescription, type ModelStatus, trainingReason } from "./ModelSummary";

const snapshot: ModelStatus = {
  owner: "advance-screening", mode: "SERVICE",
  model: {status: "MISSING", blocker: "ASC_MODEL_NOT_CONFIGURED", info: null},
  labels: {digest: "sha256:" + "a".repeat(64), operator_decisions_total: 0,
    eligible_count: 0, positive_count: 0, negative_count: 0, excluded_count: 0, blocker: null},
  training: {trainer_available: true, active: false, latest: null},
};
const render = (value: ModelStatus | undefined, stale = false) => renderToStaticMarkup(
  <ModelSummary snapshot={value} stale={stale} keycloak={{} as Keycloak} ru onRefresh={() => {}} />);

describe("owned model fourth row", () => {
  it.each([
    ["ADMITTED", null, "on", "Модель готова"],
    ["STAND_HEURISTIC", null, "on", "Модель готова"],
    ["REVIEW_ONLY", "ASC_QWEN_QUALITY_NOT_ADMITTED", "on", "Модель готова"],
    ["BLOCKED", "ASC_QWEN_HOST_MEMORY_BUDGET_UNAVAILABLE", "starting", "Ожидает свободную память"],
    ["BLOCKED", "ASC_QWEN_HOST_STOPPED", "off", "Модель не запущена"],
    ["BLOCKED", "ASC_QWEN_HOST_STATUS_UNAVAILABLE", "off", "Модель не запущена"],
    ["BLOCKED", "ASC_QWEN_HOST_STARTING", "starting", "Модель запускается"],
    ["MISSING", "ASC_MODEL_NOT_CONFIGURED", "off", "Модель не подключена"],
    ["UNAVAILABLE", "ASC_WORKER_UNAVAILABLE", "unknown", "Нет свежего состояния обработчика"],
  ] as const)("uses the queue indicator style for model state %s / %s", (status, blocker, phase, label) => {
    const html = render({...snapshot, model: {...snapshot.model, status, blocker}});
    expect(html).toContain(`class="processing-state processing-${phase}" role="status"`);
    expect(html).toContain('class="processing-state-indicator" aria-hidden="true"');
    expect(html).toContain(label);
    expect(html).not.toContain("Обработка включена");
  });
  it("does not display a stale or missing model snapshot as ready", () => {
    const ready: ModelStatus = {...snapshot, model: {...snapshot.model, status: "STAND_HEURISTIC", blocker: null}};
    for (const html of [render(ready, true), render(undefined)]) {
      expect(html).toContain("processing-unknown");
      expect(html).not.toContain("Модель готова");
    }
  });
  it("shows durable learning phases without implying an unverified adapter is serving", () => {
    const value: ModelStatus = {...snapshot, training: {...snapshot.training, active: true,
      validation_todo: "TODO_MVP_ASC_LORA_REAL_VALIDATION",
      cycle: {job_id: "software", phase: "RECHECK", updated_at: "2026-10-19T12:00:00Z"}}};
    expect(render(value)).toContain("Перепроверка операторской очереди");
    expect(render(value)).not.toContain("TODO_MVP");
    expect(renderToStaticMarkup(<ModelDetailsContent snapshot={value} stale={false} ru />)).toContain("Непроверенный адаптер не применяется");
    const info = {version: "Qwen/Qwen3-8B+LoRA", bundle_digest: "sha256:" + "b".repeat(64),
      admission_status: "QUALITY_ADMITTED", quality_admitted: true, training_record_count: 20, languages: ["en"]};
    expect(assertModelStatus({...snapshot, model: {status: "ADMITTED", blocker: null, info}})).toBeDefined();
    expect(() => assertModelStatus({...snapshot, model: {status: "ADMITTED", blocker: null,
      info: {...info, quality_admitted: false}}})).toThrow();
  });
  it("keeps only name and actual quantization on the card, with technical details opt-in", () => {
    const value: ModelStatus = {...snapshot, model: {status: "STAND_HEURISTIC", blocker: null,
      info: {name: "Qwen/Qwen3-8B", quantization: "Q4_K_M", version: "Qwen/Qwen3-8B@" + "c".repeat(40), bundle_digest: "sha256:" + "b".repeat(64),
        admission_status: "STAND_HEURISTIC", training_record_count: 0, languages: [],
        routing_policy: {version: "STAND_POSITIVE_RELEVANCE_V1", accept_above: 85, reject_below: 60}}}};
    expect(assertModelStatus(value)).toBe(value);
    const html = render(value);
    expect(html).toContain("Qwen3-8B · Q4_K_M");
    expect(html).toContain("Подробнее о модели");
    expect(html).not.toContain("Стенд: принять");
    expect(html).not.toContain(value.model.info!.version);
    expect(html).not.toContain(value.model.info!.bundle_digest);
    expect(html).not.toContain("самооценка не калибрована");
    const details = renderToStaticMarkup(<ModelDetailsContent snapshot={value} stale={false} ru />);
    expect(details).toContain("выше 85 — принять; 60–85 включительно — оператору; ниже 60 — отсев");
    expect(details).toContain("не является измеренной точностью");
    expect(details).toContain(value.model.info!.version);
    expect(details).toContain(value.model.info!.bundle_digest);
    expect(html).not.toContain(">Допущена<");
    expect(() => assertModelStatus({...value, model: {...value.model, info: null}})).toThrow();
  });
  it("shows Qwen review-only mode without granting automatic admission", () => {
    const info = {version: "Qwen/Qwen3-8B", bundle_digest: "sha256:" + "b".repeat(64),
      admission_status: "REVIEW_ONLY", training_record_count: 0, languages: []};
    const value: ModelStatus = {...snapshot, model: {status: "REVIEW_ONLY", blocker: null, info}};
    expect(assertModelStatus(value)).toBe(value);
    const html = render(value);
    expect(html).toContain("Qwen3-8B");
    expect(html).not.toContain("Оценка сайта — решение оператора");
    expect(renderToStaticMarkup(<ModelDetailsContent snapshot={value} stale={false} ru />)).toContain("Оценка сайта — решение оператора");
    expect(html).not.toContain(">Допущена<");
    expect(trainingReason("ASC_QWEN_LORA_EXECUTOR_NOT_IMPLEMENTED", true)).toContain("пока не подключено");
  });
  it("preserves verified model identity while memory blocks execution", () => {
    const info = {name: "Qwen/Qwen3-8B", quantization: "Q4_K_M", version: "Qwen/Qwen3-8B@revision",
      bundle_digest: "sha256:" + "b".repeat(64), admission_status: "STAND_HEURISTIC", training_record_count: 0, languages: []};
    const value: ModelStatus = {...snapshot, model: {status: "BLOCKED", blocker: "ASC_QWEN_HOST_MEMORY_BUDGET_UNAVAILABLE", info}};
    expect(assertModelStatus(value)).toBe(value);
    const html = render(value);
    expect(html).toContain("Qwen3-8B · Q4_K_M");
    expect(html).toContain("Ожидает свободную память");
    expect(html).not.toContain("Не подключена");
    expect(html).not.toContain(">Допущена<");
    expect(html).not.toContain(value.model.blocker);
    expect(render(value, true)).toContain("Данные модели не обновлены");
    const details = renderToStaticMarkup(<ModelDetailsContent snapshot={value} stale={false} ru />);
    expect(details).toContain(value.model.blocker);
    expect(details).toContain("Ожидает свободную память");
    expect(render({...value, model: {...value.model, blocker: "ASC_MODEL_VERSIONS_CONFLICT", info: null}})).toContain("причина в подробностях");
    expect(render({...value, model: {status: "UNAVAILABLE", blocker: "ASC_WORKER_UNAVAILABLE", info: null}})).toContain("Нет свежего состояния обработчика");
  });
  it("combines corpus, training state and command in the second of two cards", () => {
    const html = render(snapshot);
    expect(html.match(/<div>/g)).toHaveLength(2);
    const training = html.split("<div>")[2];
    for (const label of ["Обучение модели", "примеров для дообучения", "Использовано в рабочей модели:", "Ещё не запускалось", ">Дообучить<"]) {
      expect(training).toContain(label);
    }
    for (const label of ["Версия модели", "Обучение модели"]) {
      expect(html).toContain(label);
    }
    expect(html).toContain("Не подключена");
    expect(html).toContain("это не точность модели");
    expect(html).not.toContain('disabled=""');
  });
  it("disables commands with unknown, stale, preview, or active state", () => {
    for (const html of [render(undefined), render(snapshot, true), render({...snapshot, mode: "PREVIEW"}),
      render({...snapshot, training: {...snapshot.training, active: true}})]) {
      expect(html).toContain('disabled=""');
    }
  });
  it("does not turn unknown manifest coverage into zero or candidate into serving admission", () => {
    const info = {version: "example/site-model@release-42", bundle_digest: "sha256:" + "b".repeat(64),
      admission_status: "APPROVED", training_record_count: null, languages: ["ru", "en"]};
    const html = render({...snapshot, model: {status: "ADMITTED", blocker: null, info},
      training: {...snapshot.training, latest: {job_id: "candidate", state: "SUCCEEDED",
        reason: "ASC_TRAINING_CANDIDATE_NOT_ADMITTED", result: {training_record_count: 200,
          validation_record_count: 40, quality_admitted: false}}}});
    expect(html).toContain(">site-model<");
    expect(html).not.toContain(info.version);
    expect(html).toContain("Кандидат обучен");
    expect(html).toContain("рабочая модель не изменена");
    expect(html).toContain("TRAIN 200");
    expect(html).not.toContain("100%");
    expect(trainingReason("ASC_TRAINING_NO_LABELS", true)).toContain("Нет пригодных");
  });
  it("does not guess absent quantization and keeps stale details explicit", () => {
    const info = {version: "Qwen/Qwen3-8B@revision", bundle_digest: "sha256:" + "b".repeat(64),
      admission_status: "REVIEW_ONLY", training_record_count: 0, languages: []};
    expect(modelTitle(info)).toBe("Qwen3-8B");
    expect(modelTitle({...info, quantization: "Q8_0"})).toBe("Qwen3-8B · Q8_0");
    expect(modelTitle(null)).toBe("—");
    const value: ModelStatus = {...snapshot, model: {status: "REVIEW_ONLY", blocker: null, info}};
    const details = renderToStaticMarkup(<ModelDetailsContent snapshot={value} stale ru={false} />);
    expect(details).toContain("Data is stale");
    expect(details).toContain("Not specified");
    expect(details).toContain("Model details");
    expect(details).not.toContain("Q4_K_M");
  });
  it("rejects a foreign owner or purported admission without evidence", () => {
    expect(assertModelStatus(snapshot)).toBe(snapshot);
    for (const value of [{...snapshot, owner: "foreign"}, {...snapshot, labels: {}},
      {...snapshot, model: {...snapshot.model, status: "ADMITTED"}}]) {
      expect(() => assertModelStatus(value as ModelStatus)).toThrow();
    }
  });
  it("shows the persisted coordinator cause while training holds the queue", () => {
    const html = render({...snapshot, training: {...snapshot.training, active: true,
      cycle: {job_id: "cycle", phase: "SUBMITTED", updated_at: "2026-10-19T00:00:00Z",
        reason: "ASC_TRAINING_BRIDGE_RESULT_MISMATCH"}}});
    expect(html).toContain("Отчёт вычислителя не соответствует плану");
    expect(html).toContain("очередь удерживается");
  });
  it("describes the actual policy without reinterpreting old confidence or guessing missing thresholds", () => {
    const info = {version: "model", bundle_digest: "digest", admission_status: "STAND_HEURISTIC", training_record_count: 0, languages: []};
    expect(standRoutingDescription(info, true)).toContain("параметры не получены");
    const old = standRoutingDescription({...info, routing_policy: {version: "STAND_SELF_ASSESSMENT_V1", accept_min: 90, reject_min: 95}}, true);
    expect(old).toContain("две разные оценки");
    expect(old).not.toContain("60–85");
    expect(standRoutingDescription({...info, routing_policy: {version: "STAND_POSITIVE_RELEVANCE_V1", accept_above: 85, reject_below: 60}}, false)).toContain("60–85 inclusive");
    expect(standRoutingDescription({...info, routing_policy: {version: "STAND_POSITIVE_RELEVANCE_V1", accept_above: 90, reject_below: 60}}, true)).toContain("параметры не получены");
  });
});
