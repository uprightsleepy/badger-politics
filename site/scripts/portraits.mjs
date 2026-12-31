/** Senator portraits must work even when every external image host is unavailable. */
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { serveDist, launchBrowser, blockThirdPartyAssets } from "./lib/serve.mjs";

const base = process.env.BASE_URL ?? "http://127.0.0.1:8960";
const server = process.env.BASE_URL ? null : await serveDist(8960);
const browser = await launchBrowser();
const page = await browser.newPage();
await page.setCacheEnabled(false);
await blockThirdPartyAssets(page, base);
const representatives = JSON.parse(await readFile(new URL("../dist/data/reps.json", import.meta.url), "utf8"));
const senators = Object.entries(representatives.senate).map(([district, s]) => ({...s, seat: `senate-${district}`}));
assert.equal(senators.length, 33);
const timings = [];
// Bring the portrait into view as a reader would, then poll from Node: lazy images below the fold stay
// unfetched until they are near the viewport, and with scripting disabled the page cannot run
// waitForFunction's own poller.
const loaded = async (src) => {
  const shown = src => [...document.images].some(i => i.getAttribute("src") === src && i.complete && i.naturalWidth > 0);
  assert.ok(await page.evaluate(src => { const image = [...document.images].find(i => i.getAttribute("src") === src); image?.scrollIntoView(); return Boolean(image); }, src), `${src} missing from ${page.url()}`);
  const deadline = Date.now() + 10000;
  while (!(await page.evaluate(shown, src))) {
    assert.ok(Date.now() < deadline, `${src} did not load within 10 s`);
    await new Promise(r => setTimeout(r, 100));
  }
};
try {
  await page.setJavaScriptEnabled(false);
  for (const senator of senators) {
    assert.match(senator.image, /^\/portraits\/[a-f0-9]{64}\.webp$/);
    const start = Date.now();
    const response = await page.goto(`${base}/legislators/${senator.slug}/`, {waitUntil:"domcontentloaded"});
    assert.equal(response.status(), 200);
    assert.equal(await page.$eval(".p-head img", image => image.getAttribute("src")), senator.image);
    await loaded(senator.image);
    timings.push(Date.now() - start);
  }
  const hutton = senators.find(s => s.slug === "rob-hutton");
  assert.ok(hutton);
  for (const path of ["/districts/senate-5/", "/embed/legislators/rob-hutton/"]) {
    assert.equal((await page.goto(base + path, {waitUntil:"domcontentloaded"})).status(), 200);
    await loaded(hutton.image);
  }
  // A race page shows its incumbent only once they are confirmed on the ballot, so find one that does.
  const onBallot = [];
  for (const senator of senators) {
    const html = await readFile(new URL(`../dist/elections/2026/${senator.seat}/index.html`, import.meta.url), "utf8").catch(() => "");
    if (html.includes(`src="${senator.image}"`)) onBallot.push(senator);
  }
  assert.ok(onBallot.length > 0, "no 2026 senate race page shows an incumbent portrait");
  assert.equal((await page.goto(`${base}/elections/2026/${onBallot[0].seat}/`, {waitUntil:"domcontentloaded"})).status(), 200);
  await loaded(onBallot[0].image);
  await page.setJavaScriptEnabled(true);
  await page.goto(base + "/", {waitUntil:"domcontentloaded"});
  await page.evaluate(() => localStorage.setItem("bp-district", JSON.stringify({ad:14,sd:5})));
  await page.reload({waitUntil:"domcontentloaded"});
  await loaded(hutton.image);
  await page.goto(base + "/my-reps/", {waitUntil:"domcontentloaded"});
  await loaded(hutton.image);
  await page.goto(base + "/legislators/", {waitUntil:"domcontentloaded"});
  for (const senator of senators) {
    assert.equal(await page.$$eval(`img[src="${senator.image}"]`, images => images.length), 1);
  }
  console.log(`Portraits: all 33 senator profiles load without JavaScript or external images; district, election, embed, directory and saved-representative views pass. Cold profile + image: ${Math.min(...timings)}–${Math.max(...timings)} ms.`);
} finally {await browser.close();server?.close();}
