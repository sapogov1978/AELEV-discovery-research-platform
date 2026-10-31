import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
const {chromium} = await import(process.env.AELEV_ASC_PLAYWRIGHT_MODULE
  ? pathToFileURL(process.env.AELEV_ASC_PLAYWRIGHT_MODULE).href : "playwright");
const browser = await chromium.launch({headless: true});
const page = await browser.newPage();
const errors = [];
page.on("pageerror", error => errors.push(error.message));
const phases = [
  {desired: "PAUSED", effective: "PAUSED", enabled: false, phase: "off", label: "Обработка выключена", action: "Включить", disabled: false},
  {desired: "PAUSED", effective: "PAUSED", enabled: false, phase: "unavailable", label: "Обработка недоступна: модель не запущена", action: "Включить", blocker: "ASC_QWEN_HOST_STOPPED", disabled: true},
  {desired: "PAUSED", effective: "PAUSED", enabled: false, phase: "unavailable", label: "Обработка недоступна: модель не запущена", action: "Включить", blocker: "ASC_QWEN_HOST_STATUS_UNAVAILABLE", disabled: true},
  {desired: "RUNNING", effective: "STARTING", enabled: false, phase: "starting", label: "Обработка включается", action: "Выключить", disabled: false},
  {desired: "RUNNING", effective: "RUNNING", enabled: true, phase: "on", label: "Обработка включена", action: "Выключить", disabled: false},
  {desired: "PAUSED", effective: "DRAINING", enabled: true, phase: "stopping", label: "Обработка выключается", action: "Включить", disabled: true},
  {desired: "RUNNING", effective: "RUNNING", enabled: false, phase: "unavailable", label: "Обработка недоступна: модель не подключена", action: "Выключить", blocker: "ASC_MODEL_NOT_CONFIGURED", disabled: false},
];
let state = phases[0];
let releaseCommand;
const commands = [];
const commandHeaders = [];
const queue = {items: [], filtered_total: 0, counts: [], outcomes: {},
  queue: {depth: 12, operator_required: 0}, activity: {completed_last_hour: 0, completed_last_24_hours: 0}};
await page.route("**/api/**", async route => {
  const url = new URL(route.request().url());
  if (route.request().method() === "POST") {
    assert.equal(url.pathname, "/api/processes/worker/commands");
    commands.push(route.request().postDataJSON());
    commandHeaders.push(route.request().headers());
    await new Promise(resolve => {releaseCommand = resolve;});
    return route.fulfill({status: 202, json: {}});
  }
  if (url.pathname.endsWith("/overview")) return route.fulfill({json: {
    owner: "advance-screening", mode: "SERVICE", processing_enabled: state.enabled,
    activation_blocker: state.blocker ?? null, jobs: queue, processes: {processes: [
      {role: "worker", desired_state: state.desired, effective_state: state.effective, revision: 4},
    ]},
  }});
  if (url.pathname.endsWith("/model/status")) return route.fulfill({status: 503});
  return route.fulfill({json: {owner: "advance-screening", ...queue}});
});
try {
  for (const width of [390, 1280]) {
    await page.setViewportSize({width, height: 900});
    for (state of phases) {
      await page.goto((process.env.AELEV_ASC_UI_TEST_URL ?? "http://127.0.0.1:5184") + "/test/search.html");
      const status = page.locator(".queue-depth-metric .processing-state");
      await page.waitForFunction(phase => document.querySelector(".processing-state")?.classList.contains("processing-" + phase), state.phase);
      assert.equal(await status.textContent(), state.label);
      const styles = await status.evaluate(node => {
        const dot = node.querySelector(".processing-state-indicator");
        const button = node.parentElement.querySelector("button");
        const bounds = button.getBoundingClientRect();
        const card = button.closest(".queue-depth-metric").getBoundingClientRect();
        return {color: getComputedStyle(node).color, parentColor: getComputedStyle(node.parentElement).color,
          background: getComputedStyle(node).backgroundColor, dotColor: getComputedStyle(dot).backgroundColor,
          radius: getComputedStyle(button).borderRadius, minHeight: getComputedStyle(button).minHeight,
          fits: bounds.left >= card.left && bounds.right <= card.right, icons: button.querySelectorAll("svg").length};
      });
      assert.equal(styles.color, state.phase === "on" ? styles.parentColor : "rgb(216, 177, 90)");
      assert.equal(styles.dotColor, state.phase === "on" ? "rgb(101, 223, 181)" : "rgb(216, 177, 90)");
      assert.equal(styles.background, "rgba(0, 0, 0, 0)");
      assert.equal(styles.radius, "999px");
      assert.equal(styles.minHeight, "28px");
      assert.equal(styles.fits, true);
      assert.equal(styles.icons, 0);
      const button = page.locator(".processing-toggle");
      assert.equal(await button.textContent(), state.action);
      assert.equal(await button.isDisabled(), state.disabled);
    }
  }
  await page.evaluate(() => { crypto.randomUUID = () => { throw new Error("Browser must not generate a process command key"); }; });
  await page.locator(".processing-toggle").click();
  await page.getByRole("button", {name: "Применяем…", exact: true}).waitFor();
  assert.equal(await page.locator(".processing-toggle").isDisabled(), true);
  assert.equal(commands.length, 1);
  assert.equal(commands[0].action, "PAUSE");
  assert.equal(commands[0].expected_revision, 4);
  assert.equal(typeof commands[0].rationale, "string");
  assert.equal(commandHeaders[0].authorization, "Bearer browser-fixture");
  assert.equal(commandHeaders[0]["idempotency-key"], undefined);
  releaseCommand();
  await page.getByRole("button", {name: "Выключить обработку", exact: true}).waitFor();
  assert.deepEqual(errors, []);
  console.log("PASS Advance: queue indicator colors, states, plain button, narrow layout and worker command");
} finally { releaseCommand?.(); await browser.close(); }
