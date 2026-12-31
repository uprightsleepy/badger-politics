import { defineConfig } from "astro/config";
import sitemap from "@astrojs/sitemap";
import tailwindcss from "@tailwindcss/vite";
import { billSitemapDates } from "./src/lib/db.ts";

// Real lastmod values, from the Legislature's own action dates. A nightly
// build timestamp on 23,000 URLs tells a crawler that everything changed
// every night, which is both false and useless. A bill whose last action
// was in 2011 should say so.
// Read lazily through the same connection as pages (including WI_DATABASE_PATH).
// Typechecking needs no snapshot; real build errors must not silently lose dates.
export function serializeSitemapItem(item) {
  const path = new URL(item.url).pathname;
  const known = billSitemapDates().get(path);
  return known ? { ...item, lastmod: `${known}T00:00:00.000Z` } : item;
}

export function includeInSitemap(page) {
  const path = new URL(page).pathname;
  return path !== "/hearings/" && path !== "/following/" &&
    // State roll calls and full member records have noindex. Federal
    // histories are indexable, including their paginated continuations.
    !/^\/votes\//.test(path) &&
    !/^\/legislators\/[^/]+\/(votes|bills)\//.test(path) &&
    !/^\/local\/[^/]+\/[^/]+\/(votes|records)\//.test(path) &&
    !path.startsWith("/embed/") &&
    !/^\/legislators\/[^/]+\/money\/[^/]+\/$/.test(path) &&
    !/^\/money\/(?:committees\/)?views\/[^/]+\/$/.test(path);
}

export default defineConfig({
  site: "https://badgerpolitics.org",
  output: "static",
  integrations: [
    sitemap({
      // Shard below the search engines' 50,000-URL limit.
      entryLimit: 20000,
      filter: includeInSitemap,
      serialize: serializeSitemapItem,
    }),
  ],
  // Astro 7 defaults this to 'jsx', which drops the whitespace between a
  // text node and an inline element ("committee.<a>See every..."). Our
  // prose relies on HTML collapsing rules, so keep them.
  compressHTML: true,
  redirects: {
    // hearings folded into the calendar page; old links keep working
    "/hearings": "/calendar/#hearings",
  },
  vite: {
    plugins: [tailwindcss()],
  },
});
