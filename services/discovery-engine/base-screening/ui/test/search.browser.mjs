import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
// Use an operator-provided Playwright installation, not a runtime dependency.
const {chromium} = await import(process.env.AELEV_BSS_PLAYWRIGHT_MODULE
  ? pathToFileURL(process.env.AELEV_BSS_PLAYWRIGHT_MODULE).href : "playwright");
const browser = await chromium.launch({headless: true});
const page = await browser.newPage();
const errors = [];
page.on("pageerror", error => errors.push(error.message));
const requests = [];
let shrink = false;
let releaseDecision;
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
await page.route("**/api/**", async route => {
  const url = new URL(route.request().url());
  const json = data => route.fulfill({json: data});
  if (route.request().method() === "POST") {
    await new Promise(resolve => {releaseDecision = resolve;});
    return json({});
  }
  if (url.pathname.endsWith("/overview")) {
    await delay(1500);
    return json({frontier_by_route: {}, localizations_by_state: {}, queue: {depth: 26},
      processing_progress: {forwarded_last_hour: 0, rejected_last_hour: 0,
        forwarded_last_24_hours: 0, rejected_last_24_hours: 0}});
  }
  if (url.pathname.endsWith("/processes")) return json({processes: [], commands: [], workers: []});
  if (url.pathname.endsWith("/delivery")) return route.fulfill({status: 503});
  if (!url.pathname.endsWith("/frontier/items")) return json({});
  const scope = url.searchParams.get("scope");
  const search = url.searchParams.get("search") ?? "";
  const offset = Number(url.searchParams.get("offset"));
  requests.push({scope, search, offset});
  if (search === "broken") return route.fulfill({status: 503, json: {detail: "fixture"}});
  await delay(search === "slow" ? 650 : 30);
  const domain = `${scope}-${search || "empty"}-${offset}.example`;
  return json({items: shrink && offset ? [] : [{frontier_id: domain, domain_name: domain,
    url: "https://" + domain, state: "DISCOVERED", route: "INCOMING",
    state_explanation: "fixture", route_explanation: "fixture", triage_reason_explanations: [],
    operator_accept_ready: true, operator_reject_ready: true}],
    total: shrink ? 1 : 26, limit: 25, offset});
});
const search = page.getByRole("searchbox");
const cards = page.locator(".queue .card strong");
async function card(expected) {
  await page.waitForFunction(value => document.querySelector(".queue .card strong")?.textContent === value, expected);
}
try {
  await page.goto((process.env.AELEV_BSS_UI_TEST_URL ?? "http://127.0.0.1:5183") + "/test/search.html");
  await card("incoming-empty-0.example"); // List does not wait for overview.
  await page.getByRole("button", {name: "Вперёд", exact: true}).click();
  await card("incoming-empty-25.example");
  await delay(350);
  assert.equal(await cards.textContent(), "incoming-empty-25.example"); // No initial debounce reset.
  await search.fill("*.gov");
  assert.equal(await cards.count(), 0); // No old actionable cards during debounce.
  await page.getByRole("button", {name: "Отсеянные", exact: true}).click();
  await card("rejected-*.gov-0.example");
  assert.equal(await search.inputValue(), "*.gov");
  await page.getByRole("button", {name: "Переданные", exact: true}).click();
  await card("forwarded-*.gov-0.example");
  await search.fill("slow");
  await page.waitForFunction(() => document.querySelector(".queue")?.getAttribute("aria-busy") === "true");
  await delay(350);
  await search.fill("fast");
  await page.getByRole("button", {name: "Входящие", exact: true}).click();
  await card("incoming-fast-0.example");
  await delay(750);
  assert.equal(await cards.textContent(), "incoming-fast-0.example");
  await search.fill("");
  await card("incoming-empty-0.example");
  await page.getByRole("button", {name: "Не соответствует — отсеять", exact: true}).click();
  for (let retry = 0; !releaseDecision && retry < 200; retry++) await delay(10);
  assert.ok(releaseDecision, "decision POST was dispatched");
  await page.getByRole("button", {name: "Отсеянные", exact: true}).click();
  await card("rejected-empty-0.example");
  releaseDecision();
  await delay(200);
  assert.equal(await cards.textContent(), "rejected-empty-0.example");
  shrink = true;
  await page.getByRole("button", {name: "Вперёд", exact: true}).click();
  await card("rejected-empty-0.example");
  await delay(150);
  assert.deepEqual(requests.at(-1), {scope: "rejected", search: "", offset: 0});
  await search.fill("broken");
  await page.getByRole("alert").waitFor();
  await search.fill("restored");
  await page.getByRole("button", {name: "Входящие", exact: true}).click();
  await card("incoming-restored-0.example");
  assert.equal(await page.getByRole("alert").count(), 0);
  await page.getByRole("button", {name: "Состояние", exact: true}).click();
  await page.getByRole("button", {name: "Вернуться к обзору", exact: true}).click();
  await card("incoming-restored-0.example");
  assert.equal(await search.inputValue(), "restored");
  assert.deepEqual(errors, []);
  console.log("PASS Base: search, debounce, tabs, late replies, pagination, delayed decision, slow overview");
} catch (error) {
  console.error("Browser errors:", errors, "last requests:", requests.slice(-5));
  throw error;
} finally { releaseDecision?.(); await browser.close(); }
