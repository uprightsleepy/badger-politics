import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { serveDist, launchBrowser } from "./lib/serve.mjs";
import { gotoLayoutReady, waitForNoSearchResults } from "./lib/readiness.mjs";

const server = await serveDist(8945);
const browser = await launchBrowser();
const page = await browser.newPage();
const origin = "http://127.0.0.1:8945";
const errors = [];
page.on("pageerror", error => errors.push(error.message));
// These checks need only the local build; never fetch external portraits or sources.
await page.setRequestInterception(true);
page.on("request", request => request.url().startsWith(origin) || request.url().startsWith("data:") ? request.continue() : request.abort());
try {
  await page.setViewport({ width: 390, height: 844 });
  await gotoLayoutReady(page, origin + "/subjects/");
  assert.equal(await page.$eval("h1", el => el.textContent), "Find Wisconsin Bills");
  assert.equal(await page.$$eval('[aria-labelledby="browse-heading"] a', links => links.length), 8);
  assert.ok(await page.$$eval("[data-subject-row]", rows => rows.length) > 1000, "complete official index remains available");
  for (const [query, title] of [["rent", "Landlord and tenant"], ["daycare", "Day care"], ["car insurance", "Insurance: Motor vehicle"]]) {
    await page.$eval("#q", (el, value) => { el.value = value; el.dispatchEvent(new Event("input", { bubbles: true })); }, query);
    await page.waitForFunction(wanted => [...document.querySelectorAll("#related-subject-links a")].some(a => a.textContent === wanted), {}, title);
    assert.ok(await page.$eval("#related-subjects", el => !el.hidden));
    assert.equal(await page.$$eval("#related-subject-links a", links => links.some(a => a.textContent.includes("Lieutenant"))), false);
  }
  await page.goto(origin + "/subjects/?q=child%20care", { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#search-results > a", { timeout: 30000 });
  assert.ok(await page.evaluate(() => document.getElementById("related-subjects").getBoundingClientRect().top < document.getElementById("search-results").getBoundingClientRect().top), "related subjects are visible before the result list");
  assert.equal(await page.$eval('[data-type-chip="Bill|Resolution"]', el => el.getAttribute("aria-pressed")), "true");
  assert.ok(await page.$$eval("#search-results > a", links => links.every(a => new URL(a.href).pathname.startsWith("/bills/"))), "bill search excludes unrelated page types");
  await page.evaluate(await readFile(new URL("../node_modules/axe-core/axe.min.js", import.meta.url), "utf8"));
  const accessibility = await page.evaluate(() => axe.run(document, { runOnly: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa", "best-practice"] }));
  assert.deepEqual(accessibility.violations.map(v => ({ id: v.id, nodes: v.nodes.length })), [], "expanded search and suggestions are accessible");
  const count = await page.$$eval("#search-results > a", links => links.length);
  await page.click("#search-more");
  await page.waitForFunction(n => document.querySelectorAll("#search-results > a").length > n, {}, count);
  await page.select("#f-session", "2025-2026 Regular Session");
  await page.waitForFunction(() => document.querySelector("#search-status")?.textContent.includes("matches shown"));
  await page.click("#search-clear");
  assert.equal(await page.$eval('[data-type-chip="Bill|Resolution"]', el => el.getAttribute("aria-pressed")), "true", "clearing filters keeps the bill scope");
  assert.equal(new URL(page.url()).searchParams.has("session"), false);
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForSelector("#search-results > a", { timeout: 30000 });
  assert.equal(await page.$eval("#q", el => el.value), "child care");
  await page.goto(origin + "/bills/", { waitUntil: "domcontentloaded" });
  await page.goBack({ waitUntil: "domcontentloaded" });
  await page.waitForSelector("#search-results > a", { timeout: 30000 });
  assert.equal(await page.$eval("#q", el => el.value), "child care");
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewport({ width, height: 900 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `discovery fits at ${width}px`);
  }
  await page.type("#subject-filter", "daycare");
  assert.equal(await page.$$eval('[data-subject-row]:not(.sorted-hidden) a', links => links.map(a => a.textContent).join()), "Day care");
  const visibleSubjects = () => page.$$eval("[data-subject-row]", rows => rows
    .filter(row => row.getClientRects().length > 0)
    .map(row => row.querySelector("a").textContent));
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewport({ width, height: 900 });
    assert.deepEqual(await visibleSubjects(), ["Day care"], `only matching subjects are visibly rendered at ${width}px`);
  }
  assert.equal(new URL(page.url()).searchParams.get("subject"), "daycare");
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => document.getElementById("subject-filter").value === "daycare");
  assert.equal(await page.$$eval('[data-subject-row]:not(.sorted-hidden) a', links => links.map(a => a.textContent).join()), "Day care");
  assert.deepEqual(await visibleSubjects(), ["Day care"], "filtered subjects remain hidden after reload");
  await page.goto(origin + "/bills/", { waitUntil: "domcontentloaded" });
  await page.goBack({ waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => document.getElementById("subject-filter").value === "daycare");
  assert.deepEqual(await visibleSubjects(), ["Day care"], "filtered subjects remain hidden after back navigation");
  await page.click('[data-filter-clear="subject-filter"]');
  assert.equal(new URL(page.url()).searchParams.has("subject"), false);
  assert.equal(await page.$$eval("[data-subject-row].sorted-hidden", rows => rows.length), 0);
  assert.equal(await page.$eval("#q", el => el.value), "child care", "index filter is independent of bill search");
  await page.$eval("#q", el => { el.value = "zzzznonexistentrecordzzzz"; el.dispatchEvent(new Event("input", { bubbles: true })); });
  await waitForNoSearchResults(page, "zzzznonexistentrecordzzzz");
  assert.equal(await page.$eval("#related-subjects", el => el.hidden), true);
  await page.$eval("#q", el => { el.value = ""; el.dispatchEvent(new Event("input", { bubbles: true })); });
  await page.waitForFunction(() => !new URL(location.href).searchParams.has("q"));
  assert.equal(await page.$eval("#related-subjects", el => el.hidden), true);
  await gotoLayoutReady(page, origin + "/activity/");
  assert.ok(await page.$eval("main", el => el.textContent.includes("House Roll Call") || el.textContent.includes("Senate Roll Call")), "federal vote prefixes use Title Case");
  await page.setJavaScriptEnabled(false);
  await page.goto(origin + "/subjects/", { waitUntil: "domcontentloaded" });
  assert.equal(await page.$$eval('[aria-labelledby="browse-heading"] a', links => links.length), 8, "topics work without JavaScript");
  assert.ok(await page.$$eval('[data-subject-row] a', links => links.length) > 1000, "full index works without JavaScript");
  assert.deepEqual(errors, [], "no browser errors");
  console.log("Discovery passed: aliases, bill-only results, pagination, filters, reload/back, independent official index, empty/clear states, narrow layouts and roll-call capitalization.");
} finally {
  await browser.close();
  server.close();
}
