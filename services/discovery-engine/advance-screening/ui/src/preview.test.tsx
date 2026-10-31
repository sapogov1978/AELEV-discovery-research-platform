import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type Keycloak from "keycloak-js";
import { App, JobCard, Metric, QueueEtaMetric } from "./App";
import { assertPreview, canReviewJob, canToggleProcessing, countStates, displayCompactNumber, displayCount, displayHourlyRate, displayQueueEta, queueEtaHours, jobRoute, jobState, jobsPath, safePageUrl, processingLabel, type Job, type Overview, type Queue } from "./preview";

describe("passive owner preview", () => {
  it("uses the shared filter-owner page frame", () => {
    const html = renderToStaticMarkup(<App keycloak={{} as Keycloak} />);
    expect(html).toContain('class="app-shell filter-app aelev-owner-ui"');
    expect(html).toContain('class="filter-content"');
  });

  it("separates neutral publication from historical addressed delivery", () => {
    vi.stubGlobal("location", {search: "?view=state"});
    try {
      const html = renderToStaticMarkup(<App keycloak={{} as Keycloak} />);
      expect(html).toContain("Публикация в Kafka");
      expect(html).toContain("без назначения получателя");
      expect(html).toContain("История прежней доставки");
      expect(html).toContain("не создают задолженность получателю");
      expect(html).not.toMatch(/connector-builder|ConnectorBuildRequested/);
    } finally { vi.unstubAllGlobals(); }
  });
  it("shows unknown queue state and disabled control until an authenticated snapshot", () => {
    const html = renderToStaticMarkup(<App keycloak={{} as Keycloak} />);
    expect(html).toContain("Состояние не получено");
    expect(html).toContain('aria-label="Включить обработку"');
    expect(html).toContain("Процессы и доставка");
    expect(html).not.toContain("Неактивный режим обзора");
    expect(html).not.toContain("IN_PROGRESS");
    expect(html).not.toContain("preview-notice");
    expect(html).toMatch(/<button[^>]*class="processing-toggle"[^>]*disabled=""[^>]*>Включить<\/button>/);
    expect(html).toContain("—");
    expect(html).not.toContain("<iframe");
    expect(html).not.toContain("Обучить");
    expect(html).toContain("Средняя скорость за последние 24 часа");
    expect(html).toContain("заданий/ч");
    expect(html).not.toContain("Обработано за последние 24 часа");
    expect(html).not.toContain("Обработано · всего");
    expect(html).toContain("Заданий в очереди");
    expect(html).toContain("Принято от предыдущей ступени");
    expect(html).toContain("До обработки всей очереди");
  });
  it.each([undefined, null, -1, "0", NaN, 1.5])("does not invent a count for %s", value => {
    expect(displayCount(value)).toBe("—");
  });
  it("preserves real zero", () => expect(displayCount(0)).toBe("0"));
  it.each([0, 999, 1000, 9999, 10000, 12345, 23725, 1000001, Number.MAX_SAFE_INTEGER])("retains the exact counter %s in the tooltip", value => {
    for (const language of ["ru", "en"]) {
      const html = renderToStaticMarkup(<Metric title="Count" value={value} language={language} />);
      expect(html).toContain(`title="${displayCount(value, language)}"`);
      expect(html).not.toContain(language === "ru" ? "порядка " : "about ");
    }
  });
  it.each([[999, "999"], [1000, "1 тыс."], [16888, "16,89 тыс."], [23561, "23,56 тыс."],
    [1234567, "1,23 млн"], [1234567890, "1,23 млрд"]])("uses Base-style two-decimal scaling for %s", (value, expected) => {
    expect(displayCompactNumber(value as number)).toBe(expected);
  });
  it("keeps hourly-rate units and scales the rate rather than the daily total", () => {
    const low = renderToStaticMarkup(<Metric title="Rate" value={24000} language="ru" hourly />);
    expect(low).toContain('title="1\u00a0000 заданий/ч"');
    expect(low).toContain('>1<span class="metric-unit"> тыс.</span>');
    expect(low).toContain('заданий/ч</span>');
    expect(renderToStaticMarkup(<Metric title="Rate" value={23976} language="ru" hourly />)).not.toContain("порядка");
    expect(displayCompactNumber(16888, "en")).toBe("16.89K");
    for (const value of [undefined, NaN, Infinity, -1]) expect(displayCompactNumber(value)).toBe("—");
  });
  it("describes only this owner's decision, not the next stage's purpose", () => {
    const html = renderToStaticMarkup(<App keycloak={{} as Keycloak} />);
    expect(html).toContain("Передано далее");
    expect(html).toContain("Требуют решений оператора");
    expect(html).toContain("Решения оператора");
    expect(html).toContain("само по себе не подтверждает доставку");
    expect(html).not.toMatch(/эксперт|глубок|коннектор/i);
  });
  it("lays out three explicit rows of three indicators", () => {
    const html = renderToStaticMarkup(<App keycloak={{} as Keycloak} />);
    const metrics = [...html.matchAll(/<label>([^<]+)<\/label>/g)].map(item => item[1]);
    expect(metrics.slice(0, 9)).toEqual([
      "Заданий в очереди", "Принято от предыдущей ступени", "Передано далее",
      "Отсеяно", "Требуют решений оператора", "Технические ошибки",
      "Обработано за последний час", "Средняя скорость за последние 24 часа", "До обработки всей очереди",
    ]);
    expect(html).not.toContain("Положительных решений · всего");
    expect(html).not.toContain("Решений передать далее · всего");
    expect(html).not.toContain("Отсеяно · всего");
  });
  it("rejects an active or foreign service response", () => {
    const preview = {owner: "advance-screening", mode: "PREVIEW", processing_enabled: false,
      activation_blocker: "ASC_PREVIEW_ACTIVATION_DISABLED"} as Overview;
    expect(assertPreview(preview)).toBe(preview);
    expect(() => assertPreview({...preview, mode: "ACTIVE"} as unknown as Overview)).toThrow();
    expect(() => assertPreview({...preview, owner: "base-screening"})).toThrow();
    expect(assertPreview({...preview, mode: "SERVICE", processing_enabled: true, activation_blocker: null}).processing_enabled).toBe(true);
  });
  it("does not equate a start command with a live admitted processor", () => {
    const value = {owner: "advance-screening", mode: "SERVICE", processing_enabled: false,
      activation_blocker: "ASC_MODEL_NOT_CONFIGURED", processes: {processes: [{role: "worker", desired_state: "RUNNING", revision: 2}]}} as Overview;
    expect(processingLabel(value, true)).toBe("Обработка недоступна: модель не подключена");
    expect(processingLabel({...value, processing_enabled: true}, true)).toBe("Обработка включена");
    expect(processingLabel({...value, processes: {processes: [{role: "worker", desired_state: "PAUSED", effective_state: "DRAINING", revision: 3}]}}, true)).toBe("Обработка выключается");
    expect(processingLabel({...value, activation_blocker: "ASC_QWEN_HOST_STOPPED", processes: {processes: [{role: "worker", desired_state: "PAUSED", revision: 3}]}}, true)).toBe("Обработка недоступна: модель не запущена");
    expect(processingLabel({...value, activation_blocker: "ASC_QWEN_HOST_STATUS_UNAVAILABLE", processes: {processes: [{role: "worker", desired_state: "PAUSED", revision: 3}]}}, true)).toBe("Обработка недоступна: модель не запущена");
  });
  it("permits pause during a model failure but rejects resume until the blocker clears", () => {
    const value = {owner: "advance-screening", mode: "SERVICE", processing_enabled: false,
      activation_blocker: "ASC_QWEN_HOST_STOPPED", processes: {processes: [{role: "worker", desired_state: "PAUSED", effective_state: "PAUSED", revision: 3}]}} as Overview;
    expect(canToggleProcessing(value)).toBe(false);
    expect(canToggleProcessing({...value, activation_blocker: null})).toBe(true);
    expect(canToggleProcessing({...value, processes: {processes: [{role: "worker", desired_state: "RUNNING", effective_state: "RUNNING", revision: 4}]}})).toBe(true);
  });
});

describe("rolling 24-hour average in jobs per hour", () => {
  it.each([[0, "0"], [24, "1"], [48, "2"], [12, "0,5"], [1, "0,04"], [100, "4,17"]])("converts %s daily completions to %s jobs/h", (count, expected) => {
    expect(displayHourlyRate(count)).toBe(expected);
  });
  it("uses English decimal formatting without changing the rate", () => {
    expect(displayHourlyRate(12, "en")).toBe("0.5");
  });
  it.each([undefined, null, -1, "24", NaN, Infinity, 1.5])("does not invent a rate for %s", count => {
    expect(displayHourlyRate(count)).toBe("—");
  });
});

describe("queue clearance estimate", () => {
  const queue = {counts: [{state: "PENDING", count: 3}, {state: "RUNNING", count: 1},
    {state: "RETRY", count: 2}, {state: "FAILED", count: 5}, {state: "CANCELLED", count: 7},
    {state: "COMPLETED", count: 48}], activity: {completed_last_24_hours: 48}} as Queue;
  it("uses the automatic queue and the unrounded 24-hour hourly rate", () => {
    expect(queueEtaHours(queue)).toBe(3);
    expect(queueEtaHours({...queue, activity: {...queue.activity, completed_last_24_hours: 1}})).toBe(144);
    expect(queueEtaHours({...queue, queue: {depth: 2, operator_required: 4}})).toBe(1);
    expect(queueEtaHours({...queue, queue: {depth: -1, operator_required: 0}})).toBeUndefined();
  });
  it("does not make an estimate from missing or zero throughput", () => {
    expect(queueEtaHours(undefined)).toBeUndefined();
    for (const completed of [0, -1, NaN, Infinity, 1.5, undefined]) {
      expect(queueEtaHours({...queue, activity: {...queue.activity, completed_last_24_hours: completed}} as Queue)).toBeUndefined();
    }
  });
  it("recognizes an empty automatic queue without inventing a rate", () => {
    expect(queueEtaHours({...queue, counts: [{state: "FAILED", count: 5}], activity: {...queue.activity, completed_last_24_hours: 0}})).toBe(0);
    expect(queueEtaHours({...queue, counts: [{state: "PENDING", count: -1}]})).toBeUndefined();
  });
  it.each([
    [undefined, "Нет данных"], [NaN, "Нет данных"], [-1, "Нет данных"], [0, "Очередь обработана"],
    [0.001, "Менее минуты"], [0.5, "30 мин"], [1.1, "2 ч"], [24, "1 дн"], [25, "2 дн"],
  ])("formats %s hours as %s, like Base Screening", (hours, expected) => {
    expect(displayQueueEta(hours)).toBe(expected);
  });
  it("supports English and renders time units separately from the value", () => {
    expect(displayQueueEta(25, "en")).toBe("2 days");
    const html = renderToStaticMarkup(<QueueEtaMetric queue={queue} language="ru" />);
    expect(html).toContain('3<span class="metric-unit"> ч</span>');
    expect(renderToStaticMarkup(<QueueEtaMetric queue={undefined} language="ru" />)).toContain("Нет данных");
  });
});

describe("owner queue presentation", () => {
  const job: Job = {job_id: "job-1", frontier_id: "page-1", url: "https://example.org/page",
    stage: "SCREENING", state: "COMPLETED", outcome: "ACCEPT", attempt: 1,
    created_at: "2026-10-16T00:00:00Z", finished_at: "2026-10-16T00:01:00Z"};
  it("requests server-side selection, search and pagination together", () => {
    const incoming = new URL(jobsPath("queue", 25, " example.org/a?b=1&c=2 "), "https://owner.invalid");
    expect(incoming.searchParams.get("active_only")).toBe("true");
    expect(incoming.searchParams.has("selection")).toBe(false);
    expect(incoming.searchParams.get("offset")).toBe("25");
    expect(incoming.searchParams.get("limit")).toBe("25");
    expect(incoming.searchParams.get("search")).toBe("example.org/a?b=1&c=2");
    expect(jobsPath("rejected", 0, "")).toContain("selection=rejected");
  });
  it("does not count cancellation as incoming or errors as rejection", () => {
    const queue = {counts: [{state: "PENDING", count: 2}, {state: "FAILED", count: 1},
      {state: "CANCELLED", count: 4}, {state: "COMPLETED", count: 3}]} as Queue;
    expect(countStates(queue, ["PENDING", "RETRY", "RUNNING", "FAILED"])).toBe(3);
    expect(countStates(queue)).toBe(10);
    expect(countStates(undefined)).toBeUndefined();
    expect(jobRoute({...job, state: "FAILED", outcome: "REJECT"}, true)).toBe("Решение не принято");
    expect(jobState("FAILED", true)).toContain("это не отсев");
    expect(jobState("CANCELLED", true)).toContain("не возвращено в очередь");
  });
  it.each(["javascript:alert(1)", "data:text/html,evil", "https://user:pass@example.org", null])("does not link unsafe URLs: %s", value => {
    expect(safePageUrl(value)).toBeUndefined();
  });
  it("uses Base-style cards but no Base decisions or delivery claims", () => {
    const html = renderToStaticMarkup(<JobCard job={job} ru busy={false} onDetails={() => {}} />);
    expect(html).toContain('class="card"');
    expect(html).toContain("example.org");
    expect(html).toContain("Положительное решение");
    expect(html).toContain("Подробнее");
    expect(html).not.toContain("Передано дальше");
    expect(html).not.toContain("Принять страницу");
  });
  it.each(["OPERATOR_REVIEW", "RUNNING", "RETRY", "FAILED"])("offers visible review buttons for an unresolved %s job", state => {
    const review = {...job, state, outcome: null, review_pending: true};
    expect(canReviewJob(review)).toBe(true);
    const html = renderToStaticMarkup(<JobCard job={review} ru busy={false} onDetails={() => {}} onReview={() => {}} />);
    expect(html).toContain(">Передать далее</button>");
    expect(html).toContain(">Отсеять</button>");
    expect(html).toContain(">Подробнее</button>");
    expect(html).toContain('class="danger"');
  });
  it.each(["COMPLETED", "CANCELLED", "PENDING"])("never offers review actions for %s", state => {
    const review = {...job, state, review_pending: true};
    expect(canReviewJob(review)).toBe(false);
    const html = renderToStaticMarkup(<JobCard job={review} ru busy={false} onDetails={() => {}} onReview={() => {}} />);
    expect(html).not.toContain(">Передать далее</button>");
    expect(html).not.toContain(">Отсеять</button>");
  });
  it("does not enable decisions for technical failures, passive preview or invalid attempts", () => {
    const review = {...job, state: "OPERATOR_REVIEW", review_pending: true};
    expect(canReviewJob({...review, review_pending: false})).toBe(false);
    for (const attempt of [0, -1, NaN, 1.5]) expect(canReviewJob({...review, attempt})).toBe(false);
    const passive = renderToStaticMarkup(<JobCard job={review} ru busy={false} onDetails={() => {}} />);
    expect(passive).not.toContain(">Отсеять</button>");
    const busy = renderToStaticMarkup(<JobCard job={review} ru busy onDetails={() => {}} onReview={() => {}} />);
    expect([...busy.matchAll(/<button[^>]*disabled=""/g)]).toHaveLength(3);
  });
  it.each([
    ["ACCEPT", true], ["REVIEW", true], ["ACCEPT", false], ["REVIEW", false],
  ] as const)("does not name downstream responsibilities for %s (ru=%s)", (outcome, ru) => {
    const route = jobRoute({...job, outcome}, ru);
    expect(route).not.toMatch(/эксперт|глубок|коннектор|expert|deep|connector/i);
    expect(route).not.toMatch(/доставлено|delivered/i);
    if (outcome === "REVIEW") expect(route).toBe(ru ? "Решение передать далее" : "Decision to pass on");
  });
  it("renders retained content only as text", () => {
    const html = renderToStaticMarkup(<JobCard job={{...job, url: 'javascript:alert(1)', error_code: '<script>alert(1)</script>'}} ru busy={false} onDetails={() => {}} />);
    expect(html).not.toContain("<script>");
    expect(html).not.toContain("href=");
    expect(html).toContain("&lt;script&gt;");
  });
});
