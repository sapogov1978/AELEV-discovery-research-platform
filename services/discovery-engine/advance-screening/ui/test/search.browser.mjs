import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
const {chromium} = await import(process.env.AELEV_ASC_PLAYWRIGHT_MODULE
  ? pathToFileURL(process.env.AELEV_ASC_PLAYWRIGHT_MODULE).href : "playwright");
const browser = await chromium.launch({headless: true});
const page = await browser.newPage();
const errors = [];
page.on("pageerror", error => errors.push(error.message));
const requests = [];
let shrink = false;
let slowDetail = false;
let releaseDecision;
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const activity = {completed_last_hour: 0, completed_last_24_hours: 0};
const job = domain => ({job_id: domain, url: "https://" + domain, state: "OPERATOR_REVIEW",
  review_pending: true, attempt: 1, created_at: "2026-10-18T00:00:00Z"});
await page.route("**/api/**", async route => {
  const url = new URL(route.request().url());
  const json = data => route.fulfill({json: data});
  if (route.request().method() === "POST") {
    await new Promise(resolve => {releaseDecision = resolve;});
    return json({});
  }
  if (url.pathname.endsWith("/overview")) {
    await delay(1500);
    return json({owner: "advance-screening", mode: "SERVICE", processing_enabled: false,
      jobs: {counts: [], outcomes: {}, activity}, processes: {processes: []}});
  }
  if (url.pathname.endsWith("/model/status")) return route.fulfill({status: 503});
  if (url.pathname.endsWith("/evidence")) {
    await delay(slowDetail ? 650 : 10);
    return json({owner: "advance-screening", ...job(decodeURIComponent(url.pathname.split("/").at(-2))),
      result: {documents: [{request: {document: {text: "Fixture evidence"}}}]}});
  }
  if (!url.pathname.endsWith("/jobs")) return json({});
  const scope = url.searchParams.get("selection") ?? "queue";
  const search = url.searchParams.get("search") ?? "";
  const offset = Number(url.searchParams.get("offset"));
  requests.push({scope, search, offset});
  if (search === "broken") return route.fulfill({status: 503, json: {detail: "fixture"}});
  await delay(search === "slow" ? 650 : 30);
  const domain = `${scope}-${search || "empty"}-${offset}.example`;
  return json({owner: "advance-screening", items: shrink && offset ? [] : [job(domain)],
    filtered_total: shrink ? 1 : 26, counts: [], outcomes: {}, activity});
});
const search = page.getByRole("searchbox");
const cards = page.locator(".queue .card strong");
async function card(expected) {
  expected = expected.replaceAll("*", "%2A"); // Chromium serializes this synthetic host.
  try {
    await page.waitForFunction(value => document.querySelector(".queue .card strong")?.textContent === value, expected, {timeout: 5000});
  } catch (error) {
    console.error("Expected", expected, "cards", await cards.allTextContents());
    throw error;
  }
}
try {
  await page.goto((process.env.AELEV_ASC_UI_TEST_URL ?? "http://127.0.0.1:5184") + "/test/search.html");
  await card("queue-empty-0.example");
  assert.equal(await page.locator(".history-filter").count(), 0);
  await page.getByRole("button", {name: "Далее", exact: true}).click();
  await card("queue-empty-25.example");
  await delay(350);
  assert.equal(await cards.textContent(), "queue-empty-25.example");
  await search.fill("*.gov");
  assert.equal(await cards.count(), 0);
  await page.getByRole("button", {name: "Отсеяно", exact: true}).click();
  await card("rejected-*.gov-0.example");
  assert.equal(await search.inputValue(), "*.gov");
  await page.getByRole("button", {name: "Положительные решения", exact: true}).click();
  await card("accepted-*.gov-0.example");
  assert.equal(await page.locator(".history-filter").count(), 0);
  await page.getByRole("button", {name: "Решения оператора", exact: true}).click();
  await card("operator-*.gov-0.example");
  const history = page.locator(".history-filter select");
  assert.deepEqual(await history.locator("option").evaluateAll(nodes => nodes.map(node => node.value)), ["operator", "uncertain"]);
  await history.selectOption("uncertain");
  await card("uncertain-*.gov-0.example");
  assert.equal(await page.getByRole("button", {name: "Решения оператора", exact: true}).getAttribute("aria-pressed"), "true");
  assert.equal(await history.inputValue(), "uncertain");
  await page.getByRole("button", {name: "Решения оператора", exact: true}).click();
  await card("operator-*.gov-0.example");
  assert.equal(await history.inputValue(), "operator");
  await page.getByRole("button", {name: "Отсеяно", exact: true}).click();
  await card("rejected-*.gov-0.example");
  assert.deepEqual(await history.locator("option").evaluateAll(nodes => nodes.map(node => node.value)), ["rejected", "failed", "cancelled", "other"]);
  for (const selection of ["failed", "cancelled", "other"]) {
    await history.selectOption(selection);
    await card(`${selection}-*.gov-0.example`);
    assert.equal(await page.getByRole("button", {name: "Отсеяно", exact: true}).getAttribute("aria-pressed"), "true");
    assert.equal(await history.inputValue(), selection);
    assert.equal(await search.inputValue(), "*.gov");
    assert.equal(await page.locator(".tabs [aria-pressed=true]").count(), 1);
  }
  await page.getByRole("button", {name: "Далее", exact: true}).click();
  await card("other-*.gov-25.example");
  await history.selectOption("rejected");
  await card("rejected-*.gov-0.example");
  await search.fill("slow");
  await delay(300);
  await search.fill("fast");
  await page.getByRole("button", {name: "Входящие", exact: true}).click();
  await card("queue-fast-0.example");
  assert.equal(await page.locator(".history-filter").count(), 0);
  await delay(750);
  assert.equal(await cards.textContent(), "queue-fast-0.example");
  await search.fill("");
  await card("queue-empty-0.example");
  slowDetail = true;
  await page.getByRole("button", {name: "Подробнее", exact: true}).click();
  await page.getByRole("button", {name: "Решения оператора", exact: true}).click();
  await card("operator-empty-0.example");
  await delay(750);
  assert.equal(await page.locator("dialog[open]").count(), 0);
  slowDetail = false;
  await page.getByRole("button", {name: "Передать далее", exact: true}).click();
  for (let retry = 0; !releaseDecision && retry < 200; retry++) await delay(10);
  assert.ok(releaseDecision, "decision POST was dispatched");
  await page.getByRole("button", {name: "Отсеяно", exact: true}).click();
  await card("rejected-empty-0.example");
  releaseDecision();
  await delay(200);
  assert.equal(await cards.textContent(), "rejected-empty-0.example");
  shrink = true;
  await page.getByRole("button", {name: "Далее", exact: true}).click();
  await card("rejected-empty-0.example");
  await delay(150);
  assert.deepEqual(requests.at(-1), {scope: "rejected", search: "", offset: 0});
  await search.fill("broken");
  await page.getByRole("alert").waitFor();
  await search.fill("restored");
  await page.getByRole("button", {name: "Входящие", exact: true}).click();
  await card("queue-restored-0.example");
  assert.equal(await page.getByRole("alert").count(), 0);
  await page.getByRole("button", {name: "Процессы и доставка", exact: true}).click();
  await page.getByRole("button", {name: "К очередям", exact: true}).click();
  await card("queue-restored-0.example");
  assert.equal(await search.inputValue(), "restored");
  assert.deepEqual(errors, []);
  console.log("PASS Advance: contextual history choices, active parent tabs, filter reset/search/pagination, late replies/details, delayed decision, slow overview");
} catch (error) {
  console.error("Browser errors:", errors, "last requests:", requests.slice(-5));
  throw error;
} finally { releaseDecision?.(); await browser.close(); }
