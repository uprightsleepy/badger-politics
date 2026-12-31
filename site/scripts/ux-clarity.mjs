/** Verify progressive disclosure, agenda navigation, and reference controls. */
import assert from "node:assert/strict";
import { serveDist, launchBrowser } from "./lib/serve.mjs";
import { gotoLayoutReady } from "./lib/readiness.mjs";

const base = "http://127.0.0.1:8969";
const server = await serveDist(8969);
const browser = await launchBrowser();
const page = await browser.newPage();
const errors = [];
page.on("pageerror", error => errors.push(error.message));
let calendarFails = false;
await page.setRequestInterception(true);
page.on("request", request => {
  if (calendarFails && request.url() === base + "/data/calendar.json") return request.abort();
  return request.url().startsWith(base) || request.url().startsWith("data:") ? request.continue() : request.abort();
});
const go = path => gotoLayoutReady(page, base + path);
const visible = selector => page.$eval(selector, el => el.getClientRects().length > 0);
try {
  for (const width of [390, 1280]) {
    await page.setViewport({ width, height: 900 });
    await go("/calendar/");
    assert.equal(await visible("#month-agenda"), width < 640);
    assert.equal(await visible("#month-grid"), width >= 640);
    await page.click('[data-calendar-view="agenda"]');
    const calendar = await fetch(base + "/data/calendar.json").then(r => r.json());
    const first = Object.keys(calendar).filter(date => calendar[date].length).sort().at(-1);
    assert.ok(first, "calendar has a dated source record");
    // Navigate with the reader's month controls to an actual saved event.
    const target = Number(first.slice(0, 4)) * 12 + Number(first.slice(5, 7)) - 1;
    const now = new Date();
    let current = now.getFullYear() * 12 + now.getMonth();
    assert.ok(Math.abs(target - current) < 120, "test event is within the navigation window");
    while (current !== target) {
      await page.click(current < target ? "#next" : "#prev");
      current += current < target ? 1 : -1;
    }
    const expected = Object.entries(calendar).filter(([date]) => date.startsWith(first.slice(0, 7))).sort(([a], [b]) => a.localeCompare(b)).flatMap(([, events]) => events);
    const rows = await page.$$eval("[data-agenda-event]", els => els.map(el => ({ text: el.textContent, links: [...el.querySelectorAll("a")].map(a => a.getAttribute("href")) })));
    assert.equal(rows.length, expected.length);
    expected.forEach((event, i) => {
      assert.ok(rows[i].text.includes(event.label));
      if (event.detail) assert.ok(rows[i].text.includes(event.detail));
      if (event.url?.startsWith("https://")) assert.ok(rows[i].links.includes(event.url));
    });
    await page.focus('[data-calendar-view="grid"]');
    await page.keyboard.press("Enter");
    assert.ok(await visible("#month-grid"));
    assert.equal(await visible("#month-agenda"), false);
    await page.click("#grid button");
    assert.ok(await visible("#day-panel"));
    assert.match(await page.$eval("#day-label", el => el.textContent), /Selected Day/);
    await page.click("#next");
    assert.equal(await visible("#day-panel"), false, "changing months clears the old selected day");

    await go("/districts/senate-21/");
    const summary = await page.$('summary:has(img[src*="maps/seats/"])');
    assert.ok(summary, "district has a compact map disclosure");
    assert.equal(await summary.evaluate(el => el.parentElement.open), false);
    await summary.focus(); await page.keyboard.press("Enter");
    assert.equal(await summary.evaluate(el => el.parentElement.open), true);
    assert.ok(await summary.evaluate(el => el.parentElement.innerText.includes("2024")));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));

    await go("/legislators/compare/");
    assert.ok(await page.$eval("#compare-session", el => el.value === [...el.options].map(option => option.value).filter(value => /^\d{4}$/.test(value)).sort().at(-1)), "comparison begins with the latest regular session");
    for (const path of ["/laws/2025/", "/vetoes/2025/attempts/"]) {
      await go(path);
      const archive = await page.$('details:has(nav[aria-label$="archive sessions"])');
      assert.ok(archive, "record archives expose a session chooser");
      await archive.$eval("summary", el => el.focus()); await page.keyboard.press("Enter");
      const links = await archive.$$eval("a", els => els.map(el => ({ href: el.getAttribute("href"), current: el.getAttribute("aria-current") })));
      assert.ok(links.length > 1 && links.some(link => link.current === "true"));
      for (const link of links) assert.equal((await fetch(base + link.href)).status, 200, `archive destination ${link.href} exists`);
    }
    await go("/data/");
    await page.evaluate(() => { globalThis.__copied = ""; Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async value => { globalThis.__copied = value; } } }); });
    const endpoint = await page.$eval("[data-copy-endpoint]", el => el.dataset.copyEndpoint);
    await page.click("[data-copy-endpoint]");
    assert.equal(await page.evaluate(() => globalThis.__copied), "https://badgerpolitics.org" + endpoint);
    await page.evaluate(() => { navigator.clipboard.writeText = async () => { throw new Error("denied"); }; });
    await page.click("[data-copy-endpoint]");
    await page.waitForFunction(() => document.querySelector("#endpoint-copy-status").textContent.includes("Select and copy"));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  await page.setViewport({ width: 390, height: 900 });
  calendarFails = true;
  await page.goto(base + "/calendar/", { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => document.querySelector("#month-label").textContent === "Calendar unavailable");
  assert.ok(await visible("#month-agenda"));
  assert.match(await page.$eval("#agenda-events", el => el.innerText), /hearings list/);
  calendarFails = false;
  await page.setJavaScriptEnabled(false);
  for (const path of ["/calendar/", "/data/", "/districts/senate-21/"]) {
    const response = await page.goto(base + path, { waitUntil: "load" });
    assert.equal(response.status(), 200);
    assert.ok(await visible("main"));
    if (path === "/calendar/") assert.ok(await page.$("#hearings"));
    if (path === "/data/") assert.equal(await visible("[data-copy-endpoint]"), false);
  }
  assert.deepEqual(errors, []);
  console.log("UX clarity: mobile agenda, month navigation, event completeness, keyboard maps, regular-session default, endpoint copy/fallback, calendar failure and no-JS access passed.");
} finally { await browser.close(); server.close(); }
