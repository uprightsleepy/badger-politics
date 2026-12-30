import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
import { join } from "node:path";
import { tmpdir } from "node:os";

const origin = "https://badgerpolitics.org";
const html = (path, extra = "", title = "Wisconsin politics") => `<html><head><title>${title}</title><link rel="canonical" href="${origin}${path}"><meta name="description" content="Public records">${extra}</head><body><h1>Records</h1></body></html>`;

test("release SEO gate catches sitemap omissions, duplicates, noindex, wrong hosts and dates", async () => {
  const mod = await import("../lib/seo.mjs").catch(() => ({}));
  assert.equal(typeof mod.verifySitemap, "function");
  const dir = await mkdtemp(join(tmpdir(), "badger-seo-"));
  const bill = "/bills/2011/ab1/";
  const federal = "/federal/test/votes/2/";
  const dates = new Map([[bill, "2011-07-08"]]);
  const page = async (path, extra = "", title) => {
    await mkdir(join(dir, path), { recursive: true });
    await writeFile(join(dir, path, "index.html"), html(path, extra, title));
  };
  const sitemap = async (entries) => {
    await writeFile(join(dir, "sitemap-index.xml"), `<sitemapindex><sitemap><loc>${origin}/sitemap-0.xml</loc></sitemap></sitemapindex>`);
    await writeFile(join(dir, "sitemap-0.xml"), `<urlset>${entries.map(([path, date]) => `<url><loc>${path.startsWith("http") ? path : origin + path}</loc>${date ? `<lastmod>${date}</lastmod>` : ""}</url>`).join("")}</urlset>`);
  };
  try {
    await page(bill);
    await page(federal);
    await page("/following/", '<meta content="noindex, follow" name="robots">');
    await page("/hearings/", '<meta http-equiv="refresh" content="0;url=/calendar/">');
    // Astro's redirect document has an implicit head, not <head>...</head>.
    await writeFile(join(dir, "hearings/index.html"), '<!doctype html><title>Redirecting</title><meta http-equiv="refresh" content="0;url=/calendar/"><body><a href="/calendar/">Calendar</a></body>');
    await writeFile(join(dir, "404.html"), html("/404/"));
    await sitemap([[bill, "2011-07-08T00:00:00.000Z"], [federal]]);
    assert.deepEqual((await mod.verifySitemap(dir, dates)).errors, []);
    await sitemap([[bill, "2026-12-29"], [bill], ["/following/"], ["/hearings/"], ["https://example.com/other/"]]);
    const errors = (await mod.verifySitemap(dir, dates)).errors.join("\n");
    for (const pattern of [/duplicate/i, /noindex/i, /redirect/i, /origin/i, /lastmod/i, /missing.*federal/i]) assert.match(errors, pattern);
    await page("/topics/schools/", "", "Schools");
    await page("/districts/senate-5/", "", "Senate District 5");
    await sitemap([[bill, "2011-07-08T00:00:00.000Z"], [federal], ["/topics/schools/"], ["/districts/senate-5/"]]);
    assert.match((await mod.verifySitemap(dir, dates)).errors.join("\n"), /Wisconsin.*title/);
    await page("/topics/schools/", "", "Wisconsin school funding and education bills");
    await page("/districts/senate-5/", "", "Wisconsin Senate District 5: senator and elections");
    assert.deepEqual((await mod.verifySitemap(dir, dates)).errors, []);
    await writeFile(join(dir, "sitemap-index.xml"), "<sitemapindex></sitemapindex>");
    assert.match((await mod.verifySitemap(dir, dates)).errors.join("\n"), /index/i);
  } finally { await rm(dir, { recursive: true, force: true }); }
});
