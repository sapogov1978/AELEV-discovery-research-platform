import { renderToStaticMarkup } from "react-dom/server";
import type Keycloak from "keycloak-js";
import { describe, expect, it } from "vitest";
import { bearer, Dashboard, ModelSummary, OperatorDecisionDialog, type Overview, QueuePanel, QueueProcessingControl } from "./App";

const value: Overview = {
  owner: "deep-screening",
  snapshot_at: "2026-10-26T12:00:00Z",
  product_state: "IN_PROGRESS",
  processing: { state: "UNAVAILABLE", requested: false, command_available: false, blocker: "DSS_MODEL_NOT_CONFIGURED", revision: 0 },
  input: { contracts: ["AdvanceScreeningSiteAccepted", "UserResearchTargetAdmittedV2"], scope_mode: "INTERNET", scope_revision: 0, queue_depth: 1, received: 2, user_list_domains: 1, active: 0, review: 0, enrichment_pending: 0, technical_failures: 0, connected: true, error: "", items: [{ job_id: "deep-job-one", site_id: "sha256:one", site_url: "https://example.test/", acceptance_id: "accept-one", recorded_at: "2026-10-27T00:00:00Z", admission_basis: "OPERATOR_ACCEPT", state: "PENDING", revision: 0, operator_dry_run: true }] },
  surface: { sensor_candidates: 0, suitable: 0, unsuitable: 0, sections: 0, pages: 0, packages: 0 },
  activity: { completed_last_hour: 0, completed_last_24_hours: 0, observed_at: "2026-10-26T12:00:00Z" },
  model: { compute_mode: "OPAQUE_PROVIDER", state: "NOT_CONFIGURED", blocker: "DSS_MODEL_NOT_CONFIGURED", release_digest: null, capabilities: ["INFERENCE"], observed_at: null },
  gates: [{ id: "model-connector", state: "BLOCKED", reason: "not connected" }],
};

describe("Deep Screening dashboard", () => {
  it("refreshes and sends only its own bearer token to the owner API", async () => {
    let refreshed = 0;
    const keycloak = {
      token: "deep-owner-token",
      updateToken: async (minimumValidity: number) => {
        refreshed = minimumValidity;
        return true;
      },
    } as unknown as Keycloak;

    await expect(bearer(keycloak)).resolves.toEqual({
      Authorization: "Bearer deep-owner-token",
    });
    expect(refreshed).toBe(30);
  });

  it("uses the shared filter-owner page frame", () => {
    const html = renderToStaticMarkup(<Dashboard data={value} />);
    expect(html).toContain('class="app-shell filter-app aelev-owner-ui deep-app"');
    expect(html).toContain('class="filter-content"');
  });

  it("shows the admitted input and honest unavailable processing state", () => {
    const html = renderToStaticMarkup(<Dashboard data={value} />);
    expect(html).toContain("Глубокий скрининг");
    expect(html).not.toContain("<h1>Deep Screening</h1>");
    expect(html).toContain("Обработка недоступна");
    expect(html).toContain("Модель не настроена");
    expect(html).not.toContain("PAUSED");
    expect(html).toContain("Домены в очереди");
    expect(html).toContain("Из пользовательского списка");
    expect(html).not.toContain("Принято от предыдущей ступени");
    expect(html).toContain("Отобранные домены");
    expect(html).toContain("Отсеяно");
    expect(html).toContain("Ожидают обогащения моделью");
    expect(html).toContain("Технические ошибки");
    expect(html).toContain('class="summary queue-summary" data-layout="three-by-two"');
    expect(html).toContain("Обработано за последний час");
    expect(html).toContain("Средняя скорость за последние 24 часа");
    expect(html).toContain("доменов/ч");
    expect(html).toContain("До обработки всей очереди");
    expect(html.match(/class="metric(?: |")/g)).toHaveLength(11);
    expect(html).not.toContain("Пригодные сенсоры");
    expect(html).not.toContain("Поверхность сенсора");
    expect(html).not.toContain("Места наблюдения ещё не сформированы");
    expect(html).not.toContain("MiniLM");
    expect(html).not.toContain("Навигация Deep Screening");
    expect(html).not.toContain(">Обзор</button>");
    expect(html).not.toContain(">Очередь</button>");
    expect(html).not.toContain(">Модель</button>");
    expect(html).not.toContain(">Состояние</button>");
    expect(html).toContain("Работа сервиса");
    expect(html).toContain("Вычислительная модель");
    expect(html).toContain("Модель не настроена");
    expect(html).toContain("Процессы и доставка");
    expect(html).not.toContain("<h2>Процессы</h2>");
    expect(html).not.toContain("<h2>Публикация в Kafka</h2>");
    expect(html).toContain("Исходный снимок");
    expect(html).not.toContain("Текущие ворота");
    expect(html).not.toContain("Локальная модель");
    expect(html).not.toContain("Техническое состояние");
    expect(html.indexOf('aria-label="Состояние модели"')).toBeLessThan(
      html.indexOf('aria-label="Очереди заданий"'),
    );
    expect(html.indexOf('aria-label="Показатели очереди"')).toBeLessThan(
      html.indexOf('aria-label="Очереди заданий"'),
    );
  });

  it("separates queue work from processes and delivery like Advance Screening", () => {
    const html = renderToStaticMarkup(<Dashboard data={value} stateView />);
    expect(html).toContain("К очередям");
    expect(html).toContain("<h2>Процессы</h2>");
    expect(html).toContain("<h2>Публикация в Kafka</h2>");
    expect(html).not.toContain("Работа сервиса");
    expect(html).not.toContain('aria-label="Показатели очереди"');
    expect(html).not.toContain('aria-label="Состояние модели"');
  });

  it("keeps section, page and package counts out of the operator interface", () => {
    const html = renderToStaticMarkup(<Dashboard data={value} />);
    expect(html).not.toContain("<span>Разделы</span>");
    expect(html).not.toContain("<span>Страницы</span>");
    expect(html).not.toContain("<span>Пакеты</span>");
    expect(html).not.toContain("SensorSurfacePackage");
    expect(html).not.toContain(">Поверхность сенсора</button>");
  });

  it("places the unavailable queue control inside the queue metric", () => {
    const html = renderToStaticMarkup(<QueueProcessingControl processing={value.processing} />);
    expect(html).toContain('class="processing-control"');
    expect(html).toContain("Обработка недоступна");
    expect(html).toContain('aria-label="Включить обработку" disabled=""');
    expect(html).toContain(">Включить</button>");
    expect(html).toContain("Вычислительная модель не подключена");
    expect(html).toContain("DSS_MODEL_NOT_CONFIGURED");
    expect(html).toContain("Запустите вычислительный модуль Глубокого скрининга");
    expect(html).not.toContain("ещё не установлены");
  });

  it("keeps pause available when a requested worker loses its model", () => {
    const html = renderToStaticMarkup(<QueueProcessingControl processing={{
      ...value.processing,
      requested: true,
      command_available: true,
    }} />);
    expect(html).toContain("Обработка недоступна");
    expect(html).toContain('aria-label="Выключить обработку"');
    expect(html).not.toContain('aria-label="Выключить обработку" disabled=""');
    expect(html).toContain(">Выключить</button>");
  });

  it("shows the accepted Advance site in the input queue", () => {
    const html = renderToStaticMarkup(<QueuePanel input={value.input} />);
    expect(html).toContain('class="panel queue-overview"');
    expect(html).toContain("Работа сервиса");
    expect(html).toContain("Входящие");
    expect(html).toContain("Отобранные домены");
    expect(html).toContain("Решения оператора");
    expect(html).toContain("Поиск по домену или URL");
    expect(html).toContain("example.test");
    expect(html).toContain("https://example.test/");
    expect(html).toContain("ОЖИДАЕТ ГЛУБОКОГО СКРИНИНГА");
    expect(html).toContain(">Решение оператора</button>");
    expect(html).not.toContain(">Отобрать</button>");
    expect(html).not.toContain(">Отсеять</button>");
  });

  it("renders the operator outcome as two horizontal selectable labels", () => {
    const source = renderToStaticMarkup(<OperatorDecisionDialog item={value.input.items[0]}
      onClose={() => undefined} onApplied={() => undefined} />);
    expect(source).toContain('class="decision-fieldset"');
    expect(source).toContain('decision-option decision-suitable selected');
    expect(source).toContain('decision-option decision-unsuitable ');
    expect(source.match(/type="radio"/g)).toHaveLength(2);
    expect(source).toContain("Отобрать домен");
    expect(source).toContain("Отсеять домен");
    expect(source).toContain("Режим проверки формы");
    expect(source).toContain(">Проверить форму</button>");
    expect(source).toContain("Что здесь нужно указать");
    expect(source).toContain("директивой модели");
    expect(source).toContain("Добавить адрес для проверки");
    expect(source).not.toContain("<span>Описание</span>");
    expect(source).toContain("Структуру сайта и родительские связи заполнять не нужно");
    expect(source).not.toContain("Предположение о форме");
    expect(source).not.toContain("Похоже на раздел");
    expect(source).not.toContain("Похоже на страницу");
    expect(source).not.toContain("<span>Путь к месту</span>");
    expect(source).not.toContain("Смысловая роль");
    expect(source).not.toContain("Иерархия адресов");
  });

  it("shows an operator-selected domain as waiting for model enrichment", () => {
    const input = {
      ...value.input,
      items: [{ ...value.input.items[0], state: "ENRICHMENT_PENDING", decision: "SUITABLE" as const, selection_source: "OPERATOR" as const }],
    };
    const html = renderToStaticMarkup(<QueuePanel input={input} />);
    expect(html).toContain("ОЖИДАЕТ ОБОГАЩЕНИЯ МОДЕЛЬЮ");
  });

  it("shows the concrete model blocker when enrichment returns to the operator", () => {
    const input = {
      ...value.input,
      items: [{ ...value.input.items[0], state: "REVIEW", decision: "SUITABLE" as const, selection_source: "OPERATOR" as const, review_reason: "Не удалось открыть указанный раздел" }],
    };
    const html = renderToStaticMarkup(<QueuePanel input={input} />);
    expect(html).toContain("МОДЕЛЬ НЕ СМОГЛА ОБОГАТИТЬ");
    expect(html).toContain("Причина возврата: Не удалось открыть указанный раздел");
  });

  it("presents the replaceable model connector without naming an implementation", () => {
    const html = renderToStaticMarkup(<ModelSummary model={value.model} />);
    expect(html).toContain("Вычислительная модель");
    expect(html).toContain("Модель не настроена");
    expect(html).toContain("Режим вычисления");
    expect(html).toContain("Непрозрачный поставщик");
    expect(html).toContain("Реализация, модель и параметры принадлежат поставщику");
    expect(html).not.toContain("Qwen");
    expect(html).not.toContain("LoRA");
  });

  it("does not call an unreachable model stopped", () => {
    const html = renderToStaticMarkup(<ModelSummary model={{ ...value.model, state: "UNREACHABLE", blocker: "DSS_MODEL_UNREACHABLE" }} />);
    expect(html).toContain("Нет связи с моделью");
    expect(html).not.toContain("Модель остановлена");
  });
});
