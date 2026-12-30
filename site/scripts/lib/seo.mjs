/** Check generated artifacts, independently of the sitemap's route filter. */
import { readdir, readFile } from "node:fs/promises";
import { join, relative, sep } from "node:path";
import { parse } from "parse5";

const ORIGIN = "https://badgerpolitics.org";
const text = (node) => node.value ?? (node.childNodes ?? []).map(text).join("");
const elements = (node) => [node, ...(node.childNodes ?? []).flatMap(elements)];
const locs = (xml) => [...xml.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1]);

export async function verifySitemap(dist, billDates) {
  const errors = [];
  const files = (await readdir(dist)).filter((f) => /^sitemap-\d+\.xml$/.test(f));
  const index = await readFile(join(dist, "sitemap-index.xml"), "utf8").catch(() => "");
  const shards = locs(index);
  if (!files.length || shards.length !== files.length ||
      files.some((f) => !shards.includes(`${ORIGIN}/${f}`))) errors.push("sitemap index does not match generated shards");
  const entries = new Map();
  for (const file of files) {
    const xml = await readFile(join(dist, file), "utf8");
    const urls = [...xml.matchAll(/<url>([\s\S]*?)<\/url>/g)];
    if (!urls.length || urls.length > 50000) errors.push(`${file}: invalid sitemap URL count`);
    for (const [, entry] of urls) {
      const location = locs(entry)[0];
      let url;
      try { url = new URL(location); } catch { errors.push(`${file}: invalid sitemap URL`); continue; }
      if (url.origin !== ORIGIN || url.search || url.hash) {
        errors.push(`sitemap origin or URL is invalid: ${location}`);
        continue;
      }
      const path = url.pathname;
      if (entries.has(path)) errors.push(`duplicate sitemap URL: ${path}`);
      const date = entry.match(/<lastmod>([^<]+)<\/lastmod>/)?.[1];
      const expected = billDates.get(path);
      if (expected ? date !== `${expected}T00:00:00.000Z` && date !== expected : date !== undefined) {
        errors.push(`sitemap lastmod does not match source date: ${path}`);
      }
      entries.set(path, date);
    }
  }

  let html = 0;
  const seen = new Set();
  async function walk(dir) {
    for (const file of await readdir(dir, { withFileTypes: true })) {
      const full = join(dir, file.name);
      if (file.isDirectory()) { await walk(full); continue; }
      if (!file.name.endsWith(".html")) continue;
      html++;
      const path = "/" + relative(dist, full).split(sep).join("/").replace(/index\.html$/, "");
      const source = await readFile(full, "utf8");
      // Only the head matters here; large bill bodies need not be parsed.
      // Astro redirect stubs use an implicit head, ending at <body>.
      const head = source.split(/<\/head\s*>|<body(?:\s|>)/i, 1)[0];
      const nodes = elements(parse(head));
      const tags = (tag) => nodes.filter((n) => n.tagName === tag).map((n) => ({
        ...Object.fromEntries(n.attrs.map((a) => [a.name, a.value])), text: text(n),
      }));
      const metas = tags("meta");
      const noindex = metas.some((m) => /^(robots|googlebot)$/i.test(m.name ?? "") && /\b(noindex|none)\b/i.test(m.content ?? ""));
      const redirect = metas.some((m) => /^refresh$/i.test(m["http-equiv"] ?? ""));
      const listed = entries.has(path);
      seen.add(path);
      if (noindex || redirect || path === "/404.html") {
        if (listed) errors.push(`sitemap includes ${noindex ? "noindex" : redirect ? "redirect" : "404"} page: ${path}`);
        continue;
      }
      if (!listed) errors.push(`sitemap missing indexable page: ${path}`);
      const canonical = tags("link").find((l) => l.rel === "canonical")?.href;
      if (canonical !== `${ORIGIN}${path}`) errors.push(`canonical mismatch: ${path}`);
      const title = tags("title")[0]?.text ?? "";
      if (!title || !metas.some((m) => m.name === "description" && m.content?.trim())) errors.push(`missing search metadata: ${path}`);
      if (/^\/(topics|districts)\//.test(path) && !title.startsWith("Wisconsin ")) errors.push(`Wisconsin missing from title: ${path}`);
    }
  }
  await walk(dist);
  for (const path of entries.keys()) if (!seen.has(path)) errors.push(`sitemap points to missing HTML: ${path}`);
  return { errors, html, urls: entries.size, lastmod: [...entries.values()].filter(Boolean).length };
}
