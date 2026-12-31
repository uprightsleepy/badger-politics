import assert from "node:assert/strict";
import { test } from "node:test";
import Database from "better-sqlite3";
import { mkdtemp, rm } from "node:fs/promises";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { spawnSync } from "node:child_process";
import * as config from "../../astro.config.mjs";
import { useDatabase } from "../../src/lib/connection.ts";

test("sitemap includes federal histories but excludes noindex and redirect routes", () => {
  assert.equal(typeof config.includeInSitemap, "function");
  for (const path of ["/", "/calendar/", "/bills/2025/ab1/", "/federal/tammy-baldwin/votes/", "/federal/tammy-baldwin/votes/2/"]) {
    assert.ok(config.includeInSitemap(`https://badgerpolitics.org${path}`), path);
  }
  for (const path of ["/following/", "/hearings/", "/votes/123/", "/legislators/test/votes/2/", "/legislators/test/bills/", "/local/madison/test/votes/", "/embed/legislators/test/", "/legislators/test/money/2024/", "/money/views/2024/", "/money/committees/views/2024/"]) {
    assert.equal(config.includeInSitemap(`https://badgerpolitics.org${path}`), false, path);
  }
});

test("sitemap excludes every council record-history kind while retaining profile and district pages", () => {
  for (const kind of ["ties", "sole-no", "dissent", "motions"]) {
    for (const suffix of ["", "2/", "100/"]) {
      assert.equal(config.includeInSitemap(`https://badgerpolitics.org/local/milwaukee/test/records/${kind}/${suffix}`), false);
    }
  }
  for (const path of ["/local/milwaukee/", "/local/milwaukee/test/", "/local/milwaukee/district/4/"]) {
    assert.ok(config.includeInSitemap(`https://badgerpolitics.org${path}`), path);
  }
});

test("a separate build process honors WI_DATABASE_PATH and fails on a missing snapshot", async () => {
  const dir = await mkdtemp(join(tmpdir(), "badger-sitemap-"));
  const path = join(dir, "snapshot.sqlite");
  const db = new Database(path);
  db.exec("CREATE TABLE bills (session_id TEXT, identifier TEXT, latest_action_date TEXT, source TEXT)");
  db.prepare("INSERT INTO bills VALUES (?,?,?,?)").run("2011", "AB 1", "2011-07-08", "official");
  db.close();
  const run = (database) => spawnSync(process.execPath, ["--experimental-strip-types", "--input-type=module", "-e",
    `import { serializeSitemapItem } from './astro.config.mjs'; console.log(JSON.stringify(serializeSitemapItem({url:'https://badgerpolitics.org/bills/2011/ab1/'})));`],
    { cwd: new URL("../../", import.meta.url), env: { ...process.env, WI_DATABASE_PATH: database }, encoding: "utf8" });
  try {
    const good = run(path);
    assert.equal(good.status, 0, good.stderr);
    assert.equal(JSON.parse(good.stdout).lastmod, "2011-07-08T00:00:00.000Z");
    const missing = run(join(dir, "missing.sqlite"));
    assert.notEqual(missing.status, 0);
    assert.match(missing.stderr, /exist|open/i);
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test("sitemap dates use the site's connection and omit restricted or undated bills", () => {
  assert.equal(typeof config.serializeSitemapItem, "function");
  const db = new Database(":memory:");
  db.exec("CREATE TABLE bills (session_id TEXT, identifier TEXT, latest_action_date TEXT, source TEXT)");
  db.prepare("INSERT INTO bills VALUES (?,?,?,?)").run("2011", "AB 1", "2011-07-08", "official");
  db.prepare("INSERT INTO bills VALUES (?,?,?,?)").run("2011", "AB 2", "2011-07-09", "legiscan");
  db.prepare("INSERT INTO bills VALUES (?,?,?,?)").run("2011", "AB 3", null, "official");
  useDatabase(db);
  try {
    const item = (path) => config.serializeSitemapItem({ url: `https://badgerpolitics.org${path}` });
    assert.equal(item("/bills/2011/ab1/").lastmod, "2011-07-08T00:00:00.000Z");
    for (const path of ["/bills/2011/ab2/", "/bills/2011/ab3/", "/districts/assembly-14/"]) assert.equal(item(path).lastmod, undefined);
    db.exec("DELETE FROM bills");
    useDatabase(db);
    assert.equal(item("/bills/2011/ab1/").lastmod, undefined, "empty CI schema works without invented dates");
    db.prepare("INSERT INTO bills VALUES (?,?,?,?)").run("2011", "AB 4", "2011-02-30", "official");
    useDatabase(db);
    assert.throws(() => item("/bills/2011/ab4/"), /Invalid bill action date/);
    db.exec("DROP TABLE bills");
    useDatabase(db);
    assert.throws(() => item("/bills/2011/ab1/"), /no such table/, "unexpected database errors must block the build");
  } finally { db.close(); }
});
