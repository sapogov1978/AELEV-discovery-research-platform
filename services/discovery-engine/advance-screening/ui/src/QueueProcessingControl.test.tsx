import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { QueueProcessingControl } from "./QueueProcessingControl";
import type { Overview } from "./preview";

function overview(desired: string, effective: string, enabled = false): Overview {
  return {owner: "advance-screening", mode: "SERVICE", processing_enabled: enabled,
    activation_blocker: null, jobs: {} as Overview["jobs"],
    processes: {processes: [{role: "worker", desired_state: desired, effective_state: effective, revision: 4}]}};
}

function render(value: Overview | undefined, busy = false, ru = true) {
  return renderToStaticMarkup(<QueueProcessingControl overview={value} busy={busy} ru={ru} onToggle={() => {}} />);
}

describe("queue processing indicator follows Base Screening", () => {
  it.each([
    ["PAUSED", "PAUSED", false, "off", "Обработка выключена", "Включить"],
    ["RUNNING", "STARTING", false, "starting", "Обработка включается", "Выключить"],
    ["RUNNING", "RUNNING", true, "on", "Обработка включена", "Выключить"],
    ["PAUSED", "DRAINING", true, "stopping", "Обработка выключается", "Включить"],
  ])("renders %s/%s without treating a command as active processing", (desired, effective, enabled, phase, label, action) => {
    const html = render(overview(desired, effective, enabled));
    expect(html).toContain(`class="processing-state processing-${phase}" role="status"`);
    expect(html).toContain('class="processing-state-indicator" aria-hidden="true"');
    expect(html).toContain(label);
    expect(html).toContain(`>${action}</button>`);
    expect(html).not.toContain("<svg");
    expect(html.includes('disabled=""')).toBe(effective === "DRAINING");
  });

  it("shows unknown state rather than a disabled queue before the first snapshot", () => {
    const html = render(undefined);
    expect(html).toContain("processing-unknown");
    expect(html).toContain("Состояние не получено");
    expect(html).toContain('disabled=""');
  });

  it("retains the model blocker instead of showing a green indicator", () => {
    const html = render({...overview("RUNNING", "RUNNING"), activation_blocker: "ASC_MODEL_NOT_CONFIGURED"});
    expect(html).toContain("processing-unavailable");
    expect(html).toContain("Обработка недоступна: модель не подключена");
    expect(html).not.toContain("processing-on\"");
  });

  it.each(["ASC_QWEN_HOST_STOPPED", "ASC_QWEN_HOST_STATUS_UNAVAILABLE"])("does not offer resume while the model is not running: %s", blocker => {
    const html = render({...overview("PAUSED", "PAUSED"), activation_blocker: blocker});
    expect(html).toContain("Обработка недоступна: модель не запущена");
    expect(html).toContain('aria-label="Включить обработку" disabled=""');
    expect(html).toContain("Запустите модель");
    expect(html).toContain("start на вычислительном компоненте Advance Screening");
    expect(html).toContain("status и probe");
    expect(html).not.toContain("Qwen");
  });

  it("shows an unknown blocker without inventing a cause or naming a model implementation", () => {
    const html = render({...overview("PAUSED", "PAUSED"), activation_blocker: "ASC_FUTURE_MODEL_BLOCKER"});
    expect(html).toContain("Обработка недоступна");
    expect(html).toContain("ASC_FUTURE_MODEL_BLOCKER");
    expect(html).toContain("блоке «Состояние модели»");
    expect(html).toContain("«Подробнее о модели»");
    expect(html).toContain("не запускает модель");
    expect(html).not.toContain("не распознал причину");
    expect(html).not.toContain("Qwen");
    expect(html).not.toContain("owner-local");
  });

  it("disables commands during submission, in preview and without a worker", () => {
    const paused = overview("PAUSED", "PAUSED");
    const busy = render(paused, true);
    expect(busy).toContain('disabled=""');
    expect(busy).toContain(">Применяем…</button>");
    expect(render({...paused, mode: "PREVIEW"})).toContain('disabled=""');
    expect(render({...paused, processes: {processes: []}})).toContain('disabled=""');
  });

  it("uses the same English actions and transition labels", () => {
    expect(render(overview("RUNNING", "STARTING"), false, false)).toContain("Processing is starting");
    expect(render(overview("RUNNING", "RUNNING", true), false, false)).toContain(">Disable</button>");
    expect(render(overview("PAUSED", "DRAINING"), false, false)).toContain("Processing is stopping");
    expect(render(overview("PAUSED", "PAUSED"), true, false)).toContain(">Applying…</button>");
  });
});
