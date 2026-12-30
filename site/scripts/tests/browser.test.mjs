import assert from "node:assert/strict";
import { access } from "node:fs/promises";
import { test } from "node:test";
import puppeteer, { TimeoutError } from "puppeteer-core";
import { blockThirdPartyAssets, launchBrowser } from "../lib/serve.mjs";

for (const base of [undefined, "https://badgerpolitics-dev.web.app"]) {
  test(`asset filtering preserves first-party images for ${base ?? "local checks"}`, async () => {
    let intercept;
    await blockThirdPartyAssets({
      setRequestInterception: async (enabled) => assert.equal(enabled, true),
      on: (event, handler) => { assert.equal(event, "request"); intercept = handler; },
    }, base);
    const decision = (url, type = "image") => {
      let result;
      intercept({ url: () => url, resourceType: () => type,
        abort: () => { result = "blocked"; }, continue: () => { result = "allowed"; } });
      return result;
    };
    assert.equal(decision(`${base ?? "http://127.0.0.1:8937"}/mark.svg`), "allowed");
    assert.equal(decision("https://other.example/portrait.jpg"), "blocked");
    assert.equal(decision("https://other.example/font.woff2", "font"), "blocked");
    assert.equal(decision("https://other.example/script.js", "script"), "allowed");
    if (base) assert.equal(decision(`${base}.example/mark.svg`), "blocked");
  });
}

test("headless Chrome uses the runner's loopback HTTPS proxy without exposing credentials", async (t) => {
  const prior = process.env.HTTPS_PROXY;
  t.after(() => {
    if (prior === undefined) delete process.env.HTTPS_PROXY;
    else process.env.HTTPS_PROXY = prior;
  });
  let flags;
  t.mock.method(puppeteer, "launch", async ({ args }) => {
    flags = args.filter((a) => a.startsWith("--proxy-server="));
    throw new Error("captured launch");
  });
  process.env.HTTPS_PROXY = "http://127.0.0.1:8123/";
  await assert.rejects(launchBrowser(), /captured launch/);
  assert.deepEqual(flags, ["--proxy-server=http://127.0.0.1:8123"]);
  for (const proxy of ["", "http://test:example@localhost:8123", "http://example.org:8080"]) {
    process.env.HTTPS_PROXY = proxy;
    await assert.rejects(launchBrowser(), /captured launch/);
    assert.deepEqual(flags, []);
  }
});

test("the harness drives Chrome without waiting for a WebSocket endpoint", async () => {
  const browser = await launchBrowser();
  try {
    assert.equal(browser.wsEndpoint(), "");
    const page = await browser.newPage();
    await page.setContent("<main><h1>Browser ready</h1></main>");
    assert.equal(await page.$eval("h1", (el) => el.textContent), "Browser ready");
  } finally {
    await browser.close();
  }
});

for (const error of [new TimeoutError("Browser startup timed out"), new Error("Browser exited")]) {
  test(`failed startup still rejects and removes its profile: ${error.message}`, async (t) => {
    let profile;
    t.mock.method(puppeteer, "launch", async ({ userDataDir }) => {
      profile = userDataDir;
      await access(profile);
      throw error;
    });
    await assert.rejects(launchBrowser(), (actual) => actual === error);
    assert.ok(profile);
    await assert.rejects(access(profile), { code: "ENOENT" });
  });
}
