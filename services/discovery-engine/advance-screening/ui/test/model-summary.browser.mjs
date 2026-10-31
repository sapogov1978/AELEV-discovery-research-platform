import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const {chromium} = await import(process.env.AELEV_ASC_PLAYWRIGHT_MODULE
  ? pathToFileURL(process.env.AELEV_ASC_PLAYWRIGHT_MODULE).href : "playwright");
const browser = await chromium.launch({headless: true});
const page = await browser.newPage();
const errors = [];
const commands = [];
let trainingResponse = 202;
page.on("pageerror", error => errors.push(error.message));
const version = "Qwen/Qwen3-8B@" + "c".repeat(40);
const digest = "sha256:" + "b".repeat(64);
let quantization = "Q4_K_M";
let memoryBlocked = false;
const queue = {items: [], filtered_total: 0, counts: [], outcomes: {},
  queue: {depth: 12, operator_required: 0}, activity: {completed_last_hour: 0, completed_last_24_hours: 0}};
await page.route("**/api/**", async route => {
  const url = new URL(route.request().url());
  if (route.request().method() !== "GET") {
    commands.push({path: url.pathname, headers: route.request().headers(), body: route.request().postDataJSON()});
    if (url.pathname === "/api/model/training") {
      if (trainingResponse === 0) return route.abort();
      return route.fulfill({status: trainingResponse, json: {job_id: "synthetic-training", state: "PENDING"}});
    }
    return route.abort();
  }
  if (url.pathname.endsWith("/model/status")) return route.fulfill({json: {
    owner: "advance-screening", mode: "SERVICE",
    model: {status: memoryBlocked ? "BLOCKED" : "STAND_HEURISTIC",
      blocker: memoryBlocked ? "ASC_QWEN_HOST_MEMORY_BUDGET_UNAVAILABLE" : null, info: {
      name: "Qwen/Qwen3-8B", version, quantization, bundle_digest: digest,
      admission_status: "STAND_HEURISTIC", training_record_count: 0, languages: [],
      routing_policy: {version: "STAND_POSITIVE_RELEVANCE_V1", accept_above: 85, reject_below: 60},
    }},
    labels: {digest: "sha256:" + "a".repeat(64), operator_decisions_total: 0,
      eligible_count: 0, positive_count: 0, negative_count: 0, excluded_count: 0, blocker: null},
    training: {trainer_available: true, active: false, latest: null},
  }});
  if (url.pathname.endsWith("/overview")) return route.fulfill({json: {
    owner: "advance-screening", mode: "SERVICE", processing_enabled: false,
    activation_blocker: null, jobs: queue, processes: {processes: [
      {role: "worker", desired_state: "PAUSED", effective_state: "PAUSED", revision: 2},
    ]},
  }});
  return route.fulfill({json: {owner: "advance-screening", ...queue}});
});
try {
  for (const width of [390, 1280]) {
    await page.setViewportSize({width, height: 900});
    await page.goto((process.env.AELEV_ASC_UI_TEST_URL ?? "http://127.0.0.1:5184") + "/test/search.html");
    const card = page.locator(".model-summary > div").first();
    await page.waitForFunction(() => document.querySelector(".model-summary strong")?.textContent === "Qwen3-8B · Q4_K_M");
    const indicator = card.locator(".processing-state");
    assert.equal(await indicator.textContent(), "Модель готова");
    assert.equal(await indicator.getAttribute("class"), "processing-state processing-on");
    const dots = await page.locator(".processing-state-indicator").evaluateAll(nodes => nodes.map(node => {
      const css = getComputedStyle(node);
      return {width: css.width, height: css.height, radius: css.borderRadius};
    }));
    assert.equal(dots.length, 2);
    assert.deepEqual(dots[0], dots[1]);
    assert.equal(await indicator.evaluate(node => getComputedStyle(node).backgroundColor), "rgba(0, 0, 0, 0)");
    assert.equal(await indicator.locator(".processing-state-indicator").evaluate(node => getComputedStyle(node).backgroundColor), "rgb(101, 223, 181)");
    assert.equal(await page.locator(".queue-depth-metric .processing-state").textContent(), "Обработка выключена");
    const cards = page.locator(".model-summary > div");
    assert.equal(await cards.count(), 2);
    const training = cards.nth(1);
    for (const label of ["Обучение модели", "примеров для дообучения", "Ещё не запускалось"]) {
      assert.ok((await training.textContent()).includes(label));
    }
    assert.equal(await training.getByRole("button", {name: "Дообучить", exact: true}).isEnabled(), true);
    const bounds = await cards.evaluateAll(nodes => nodes.map(node => {
      const {x, y, width, height} = node.getBoundingClientRect();
      return {x, y, width, height, fits: node.scrollWidth <= node.clientWidth};
    }));
    assert.ok(bounds.every(card => card.fits && card.x >= 0 && card.x + card.width <= width));
    if (width === 1280) assert.equal(bounds[0].y, bounds[1].y);
    else assert.ok(bounds[1].y >= bounds[0].y + bounds[0].height);
    const text = await card.textContent();
    for (const technical of ["@", "sha256:", "выше 85", "60–85", "ниже 60"]) assert.equal(text.includes(technical), false);
    assert.equal(await card.locator("[title]").count(), 0);
    const link = page.getByRole("button", {name: "Подробнее о модели", exact: true});
    await link.click();
    const dialog = page.getByRole("dialog", {name: "Подробнее о модели", exact: true});
    await dialog.waitFor({state: "visible"});
    const details = await dialog.textContent();
    for (const technical of [version, digest, "выше 85", "60–85 включительно", "ниже 60", "не является измеренной точностью"]) assert.ok(details.includes(technical));
    const fits = await dialog.evaluate(node => {
      const bounds = node.getBoundingClientRect();
      return bounds.left >= 0 && bounds.right <= window.innerWidth && node.scrollWidth <= node.clientWidth;
    });
    assert.equal(fits, true);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state: "detached"});
    assert.equal(await link.evaluate(node => node === document.activeElement), true);
    await link.click();
    await page.getByRole("button", {name: "Закрыть", exact: true}).click();
    await dialog.waitFor({state: "detached"});
    assert.equal(await link.evaluate(node => node === document.activeElement), true);
  }
  quantization = null;
  await page.reload();
  await page.waitForFunction(() => document.querySelector(".model-summary strong")?.textContent === "Qwen3-8B");
  await page.getByRole("button", {name: "Подробнее о модели", exact: true}).click();
  assert.ok((await page.getByRole("dialog").textContent()).includes("Не указана"));
  assert.deepEqual(commands, []);
  await page.keyboard.press("Escape");
  await page.evaluate(() => { crypto.randomUUID = () => { throw new Error("Browser must not generate a training key"); }; });
  const train = page.getByRole("button", {name: "Дообучить", exact: true});
  let sent = page.waitForResponse(response => response.url().endsWith("/api/model/training"));
  await train.click();
  await sent;
  assert.equal(commands.length, 1);
  assert.equal(commands[0].path, "/api/model/training");
  assert.equal(commands[0].headers.authorization, "Bearer browser-fixture");
  assert.equal(commands[0].headers["idempotency-key"], undefined);
  assert.deepEqual(commands[0].body, {expected_corpus_digest: "sha256:" + "a".repeat(64)});
  trainingResponse = 409;
  await train.click();
  await page.getByRole("alert").filter({hasText: "Состояние обучения изменилось"}).waitFor();
  trainingResponse = 0;
  await train.click();
  await page.getByRole("alert").filter({hasText: "Запуск не подтверждён"}).waitFor();
  trainingResponse = 202;
  sent = page.waitForResponse(response => response.url().endsWith("/api/model/training"));
  await train.click();
  await sent;
  assert.equal(commands.length, 4);
  for (const command of commands) {
    assert.equal(command.headers["idempotency-key"], undefined);
    assert.deepEqual(command.body, commands[0].body);
  }
  memoryBlocked = true;
  quantization = "Q4_K_M";
  queue.counts = [{state: "PENDING", count: 1234567}, {state: "COMPLETED", count: 1}];
  queue.queue.depth = 1234567;
  queue.intake = {received_jobs: 1234567, withdrawn_unfinished_jobs: 1};
  for (const width of [390, 1280]) {
    await page.setViewportSize({width, height: 900});
    await page.reload();
    await page.waitForFunction(() => document.querySelector(".model-summary strong")?.textContent === "Qwen3-8B · Q4_K_M");
    const metrics = page.locator(".queue-summary .metric-value");
    assert.equal((await metrics.nth(0).textContent()).trim(), "1,23 млн");
    assert.equal((await metrics.nth(1).textContent()).trim(), "1,23 млн");
    assert.equal(await metrics.nth(0).getAttribute("title"), "1\u00a0234\u00a0567");
    assert.equal(await metrics.nth(1).getAttribute("title"), "1\u00a0234\u00a0567");
    await page.getByText("Ожидает свободную память", {exact: true}).waitFor();
    const indicator = page.locator(".model-summary .processing-state");
    assert.equal(await indicator.getAttribute("class"), "processing-state processing-starting");
    assert.equal(await indicator.locator(".processing-state-indicator").evaluate(node => getComputedStyle(node).backgroundColor), "rgb(216, 177, 90)");
    assert.ok((await page.locator(".model-summary").textContent()).includes("Qwen3-8B · Q4_K_M"));
    assert.equal(await page.locator(".queue-summary .metric-value").first().evaluate(node => {
      const box = node.getBoundingClientRect();
      return box.left >= 0 && box.right <= window.innerWidth;
    }), true);
    await page.getByRole("button", {name: "Подробнее о модели", exact: true}).click();
    assert.ok((await page.getByRole("dialog").textContent()).includes("ASC_QWEN_HOST_MEMORY_BUDGET_UNAVAILABLE"));
    await page.keyboard.press("Escape");
  }
  assert.equal(commands.length, 4);
  assert.deepEqual(errors, []);
  console.log("PASS Advance: Base-style two-decimal counters without approximation prefix, exact tooltips, blocked model identity, mobile, details, headerless training, conflict and network retry");
} finally { await browser.close(); }
