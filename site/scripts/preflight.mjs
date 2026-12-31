/** Build-completeness gate. Runs between `npm run build` and any deploy.
 *
 * A deploy replaces the whole site, so shipping a partial build silently
 * deletes every page it omits. The default build covers two sessions;
 * production needs BUILD_SESSIONS=all. Nothing in the build itself says
 * which one you got, so this asserts the built tree against the database
 * that produced it rather than against a number someone remembered to
 * update.
 *
 * Usage: node scripts/preflight.mjs
 */
import { readdir, readFile, stat } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import Database from "better-sqlite3";
import { DIST } from "./lib/serve.mjs";
import { verifySitemap } from "./lib/seo.mjs";
import { billSitemapDates } from "../src/lib/db.ts";
import { coverage, integrityChecks } from "../src/lib/coverage.ts";

const DB_PATH = process.env.WI_DATABASE_PATH ?? fileURLToPath(new URL("../../data/wi.sqlite", import.meta.url));
const db = new Database(DB_PATH, { readonly: true });

let failures = 0;
const fail = (msg) => {
  console.error(`FAIL: ${msg}`);
  failures++;
};
const pass = (msg) => console.log(`ok: ${msg}`);

const exists = async (p) => {
  try {
    await stat(join(DIST, p));
    return true;
  } catch {
    return false;
  }
};

// --- every session in the database must have been built -------------------
const sessions = db
  .prepare("SELECT DISTINCT session_id FROM bills ORDER BY session_id")
  .all()
  .map((r) => r.session_id);
// a missing directory is itself a finding, so never let it throw
const subdirs = async (...parts) => {
  try {
    return (await readdir(join(DIST, ...parts), { withFileTypes: true }))
      .filter((d) => d.isDirectory())
      .map((d) => d.name);
  } catch {
    return null;
  }
};

const builtDirs = new Set((await subdirs("bills")) ?? []);
const missing = sessions.filter((s) => !builtDirs.has(s));
if (missing.length) {
  fail(
    `${missing.length} of ${sessions.length} sessions missing from the build ` +
      `(${missing.slice(0, 5).join(", ")}${missing.length > 5 ? ", …" : ""}). ` +
      `This is a partial build — deploying it would delete those pages. ` +
      `Rebuild with BUILD_SESSIONS=all.`,
  );
} else {
  pass(`all ${sessions.length} sessions built`);
}

// --- one page per bill, per legislator, per roll call ----------------------
const counts = [
  {
    what: "bill pages",
    expected: db
      .prepare("SELECT COUNT(*) AS n FROM bills")
      .get().n,
    dir: "bills",
    nested: true,
  },
  {
    what: "legislator pages",
    expected: db.prepare("SELECT COUNT(*) AS n FROM people").get().n,
    dir: "legislators",
    nested: false,
  },
  {
    what: "roll-call pages",
    expected: db
      .prepare(
        "SELECT COUNT(*) AS n FROM vote_events e JOIN bills b ON b.id = e.bill_id",
      )
      .get().n,
    dir: "votes",
    nested: false,
  },
];

for (const c of counts) {
  let built = 0;
  if (c.nested) {
    for (const session of builtDirs) {
      built += ((await subdirs(c.dir, session)) ?? []).length;
    }
  } else {
    built = ((await subdirs(c.dir)) ?? []).length;
  }
  if (built < c.expected) {
    fail(`${c.what}: built ${built}, database has ${c.expected}`);
  } else {
    pass(`${c.what}: ${built} built for ${c.expected} rows`);
  }
}

// --- money period fragments: one per sitting legislator per non-default view --
{
  const sitting = db
    .prepare("SELECT COUNT(*) AS n FROM people WHERE current_role IN ('Representative', 'Senator')")
    .get().n;
  let fragments = 0;
  for (const slugDir of (await subdirs("legislators")) ?? []) {
    fragments += ((await subdirs("legislators", slugDir, "money")) ?? []).length;
  }
  const perPerson = fragments / Math.max(sitting, 1);
  if (fragments === 0 || perPerson < 19) {
    fail(`money fragments: ${fragments} built for ${sitting} sitting legislators (expected at least 19 each)`);
  } else {
    pass(`money fragments: ${fragments} for ${sitting} sitting legislators`);
  }
}

// --- embed cards: one per sitting legislator, each with the disclaimer ------
{
  const sitting = db
    .prepare("SELECT COUNT(*) AS n FROM people WHERE current_role IN ('Representative', 'Senator')")
    .get().n;
  const cards = (await subdirs("embed", "legislators")) ?? [];
  const sample = cards.length
    ? await readFile(join(DIST, "embed", "legislators", cards[0], "index.html"), "utf-8")
    : "";
  if (cards.length < sitting) {
    fail(`legislator embeds: built ${cards.length}, ${sitting} sitting legislators`);
  } else if (!/not affiliated with the State of Wisconsin/i.test(sample)) {
    fail("embed cards are missing the independence disclaimer");
  } else {
    pass(`legislator embeds: ${cards.length}, with the disclaimer`);
  }
}

// --- the homepage's eight topic doors each open their own page ------------
{
  const topics = (await subdirs("topics")) ?? [];
  if (topics.length < 8) fail(`topic pages: ${topics.length} built, expected 8`);
  else pass(`topic pages: ${topics.length}`);
}

// --- Census figures ship with the notice the Census Data API terms require -
{
  const hasTable = db.prepare("SELECT 1 FROM sqlite_master WHERE name = 'district_demographics'").get();
  const seats = hasTable
    ? db.prepare(`SELECT DISTINCT CASE chamber WHEN 'upper' THEN 'senate' ELSE 'assembly' END
                    || '-' || district AS seat FROM district_demographics WHERE map_year = 2024`).all()
    : [];
  let bad = 0;
  for (const { seat } of seats) {
    const html = await readFile(join(DIST, "districts", seat, "index.html"), "utf-8").catch(() => "");
    if (!html.includes("Who lives here") || !html.includes("not endorsed or certified by the Census Bureau")) bad++;
  }
  if (bad) fail(`district pages: ${bad} of ${seats.length} lack Census figures or the Census notice`);
  else pass(`district pages: ${seats.length} with Census figures and notice`);
}

// --- council member pages mirror the local tables, when present ------------
const hasLocal = db
  .prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_members'")
  .get();
if (hasLocal) {
  const expected = db
    .prepare(
      "SELECT COUNT(*) AS n FROM local_members m WHERE m.is_current = 1" +
        " OR EXISTS (SELECT 1 FROM local_votes v WHERE v.tenant = m.tenant" +
        " AND v.person_id = m.person_id)",
    )
    .get().n;
  let built = 0;
  for (const bodyDir of (await subdirs("local")) ?? []) {
    built += ((await subdirs("local", bodyDir)) ?? []).filter((d) => d !== "district").length;
  }
  if (built < expected) {
    fail(`council member pages: built ${built}, database has ${expected}`);
  } else {
    pass(`council member pages: ${built} built for ${expected} members`);
  }
  const seats = db.prepare("SELECT COALESCE(SUM(seats), 0) AS n FROM local_bodies").get().n;
  let districtPages = 0;
  for (const bodyDir of (await subdirs("local")) ?? []) {
    districtPages += ((await subdirs("local", bodyDir, "district")) ?? []).length;
  }
  if (districtPages < seats) {
    fail(`council district pages: built ${districtPages}, database has ${seats} seats`);
  } else {
    pass(`council district pages: ${districtPages} built for ${seats} seats`);
  }
  let feeds = 0;
  for (const bodyDir of (await subdirs("feeds", "local")) ?? []) {
    feeds += (await readdir(join(DIST, "feeds", "local", bodyDir)).catch(() => [])).length;
  }
  if (feeds < expected) {
    fail(`council member feeds: ${feeds} files in feeds/local, expected ${expected}`);
  } else {
    pass(`council member feeds: ${feeds} files`);
  }
}

// --- the search index has to match the build it shipped with ---------------
const pfPath = join(DIST, "pagefind", "pagefind-entry.json");
if (!(await exists("pagefind/pagefind-entry.json"))) {
  fail("no pagefind index — the site would ship with search broken");
} else {
  const entry = JSON.parse(await readFile(pfPath, "utf-8"));
  const indexed = Object.values(entry.languages ?? {}).reduce(
    (sum, l) => sum + (l.page_count ?? 0),
    0,
  );
  // roll-call pages are deliberately excluded from the index
  const floor = counts[0].expected;
  if (indexed < floor) {
    fail(`search index has ${indexed} pages, fewer than the ${floor} bills alone`);
  } else {
    pass(`search index: ${indexed} pages`);
  }
}

// --- data products come from the Python pipeline, not the site build ------
// They are gitignored, so a site-only build produces a tree that looks
// complete and silently drops every feed, API file and calendar.
const products = [
  { what: "legislator feeds", dir: ["feeds", "legislators"], min: counts[1].expected },
  { what: "bill feeds", dir: ["feeds", "bills"], min: 1 },
  { what: "JSON API", dir: ["api", "v1"], min: 1 },
  { what: "calendars", dir: ["calendar"], min: 1 },
];
for (const p of products) {
  let n = 0;
  try {
    n = (await readdir(join(DIST, ...p.dir))).length;
  } catch {
    n = 0;
  }
  if (n < p.min) {
    fail(
      `${p.what}: ${n} files in ${p.dir.join("/")}, expected at least ${p.min}. ` +
        `Run \`python -m dataproducts.build\` before building the site.`,
    );
  } else {
    pass(`${p.what}: ${n} files`);
  }
}

// --- discoverability ------------------------------------------------------
// A missing sitemap or robots.txt breaks nothing a visitor can see, which
// is exactly why it would go unnoticed on a 44,000-page site.
for (const f of ["robots.txt", "sitemap-index.xml"]) {
  if (!(await exists(f))) fail(`missing ${f}`);
  else pass(`${f} present`);
}
const robots = await readFile(join(DIST, "robots.txt"), "utf-8").catch(() => "");
if (!robots.includes("sitemap-index.xml")) {
  fail("robots.txt does not point at the sitemap");
}

// --- pages that must never 404 --------------------------------------------
// Removed source pages must not survive a stale local/generated artifact.
if (await exists("lobbying")) {
  fail("withheld Eye on Lobbying pages remain in the build");
} else {
  pass("withheld lobbying pages absent");
}

let missingPages = 0;
for (const p of [
  "index.html",
  "404.html",
  "my-reps/index.html",
  "bills/index.html",
  "legislators/index.html",
  "money/index.html",
  "about/index.html",
]) {
  if (!(await exists(p))) {
    fail(`missing ${p}`);
    missingPages++;
  }
}
if (!missingPages) pass("landing pages present");

// --- pagefind attributes: Astro renders a false boolean as the string
// "false", which Pagefind reads as "exclude entirely"; the default money
// view once vanished from search that way ----------------------------------
{
  const [committee] = (await subdirs("money", "committees")) ?? [];
  const [member] = (await subdirs("federal")) ?? [];
  let bad = 0;
  for (const p of [
    "money/index.html",
    ...(committee ? [`money/committees/${committee}/index.html`] : []),
    ...(member ? [`federal/${member}/index.html`] : []),
  ]) {
    const html = await readFile(join(DIST, p), "utf-8").catch(() => "");
    if (/data-pagefind-ignore="(?!(all|index)?")/.test(html)) {
      fail(`${p}: data-pagefind-ignore carries a value Pagefind rejects`);
      bad++;
    }
  }
  if (!bad) pass("pagefind ignore attributes valid");
}

// --- About carries the live coverage table and the recorded check results -
{
  // Astro escapes apostrophes and quotes in text; compare against the plain strings
  const about = (await readFile(join(DIST, "about/index.html"), "utf-8").catch(() => ""))
    .replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
  const missing = coverage().map((s) => s.name).filter((n) => !about.includes(n));
  if (!about.includes('id="coverage"')) fail("about: coverage subsection missing");
  if (missing.length) fail(`about: coverage table lacks ${missing.join(", ")}`);
  const run = integrityChecks();
  const unlisted = run ? run.checks.filter((c) => !about.includes(c.label)).map((c) => c.name) : [];
  if (unlisted.length) fail(`about: check results lack ${unlisted.join(", ")}`);
  if (!run) fail("about: integrity_checks not recorded in meta; run importer.checks on this database before building");
  if (!missing.length && !unlisted.length && run) pass(`about: ${coverage().length} sources and ${run.checks.length} check results listed`);
  if (!(await exists("data/coverage.json"))) fail("data/coverage.json missing");
}

// --- the build time is never called a check ------------------------------
{
  const [bill] = (await subdirs("bills", "2025")) ?? [];
  let bad = 0;
  for (const p of ["index.html", "about/index.html", "money/index.html", "committees/index.html",
    "federal/index.html", "elections/2026/index.html", "districts/senate-5/index.html",
    "governors-desk/index.html", ...(bill ? [`bills/2025/${bill}/index.html`] : [])]) {
    const html = await readFile(join(DIST, p), "utf-8").catch(() => "");
    if (/last checked|, checked [A-Z][a-z]{2} \d/.test(html)) { fail(`${p}: calls the build time a check`); bad++; }
  }
  if (!bad) pass("no page calls the build time a source check");
}

// --- the disclaimer is a hard rule, so assert it shipped -------------------
const home = await readFile(join(DIST, "index.html"), "utf-8").catch(() => "");
if (!/not affiliated with the State of Wisconsin/i.test(home)) {
  fail("homepage is missing the independence disclaimer");
} else {
  pass("independence disclaimer present");
}

// Verify the output itself so route-filter and database-path regressions
// cannot silently drop source dates or hide public records from the sitemap.
const seo = await verifySitemap(DIST, billSitemapDates());
for (const error of seo.errors) fail(error);
if (!seo.errors.length) pass(`SEO: ${seo.urls} sitemap URLs, ${seo.lastmod} source dates, ${seo.html} HTML files checked`);

console.log(
  failures === 0
    ? "\npreflight passed — safe to deploy"
    : `\npreflight FAILED with ${failures} problem(s) — refusing to deploy`,
);
process.exit(failures === 0 ? 0 : 1);
