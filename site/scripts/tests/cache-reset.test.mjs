import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import Database from "better-sqlite3";
import { queries } from "./database.mjs";
import { rowStory } from "../../src/lib/billRows.ts";
import { repSummary } from "../../src/lib/repSummary.ts";

const schema = await readFile(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8");
function fixture(t, name, status) {
  const conn = new Database(":memory:");
  t.after(() => conn.close());
  conn.exec(schema);
  conn.exec("INSERT INTO sessions (id, identifier) VALUES ('2025', '2025')");
  conn.exec("INSERT INTO meta VALUES ('imported_at', '2025-10-20T00:00:00Z')");
  conn.prepare("INSERT INTO people (id,name,current_role,chamber,district) VALUES ('member',?,'Representative','lower',1)").run(name);
  conn.prepare("INSERT INTO bills (id,session_id,identifier,classification,chamber,status) VALUES ('bill','2025','AB 1','bill','lower',?)").run(status);
  return { conn, api: queries(conn) };
}

test("bill summaries reuse IDs within a snapshot and reset when the database changes", t => {
  const first = fixture(t, "First Member", "in_committee");
  const bill = first.api.billsFor("2025")[0];
  const original = rowStory(bill);
  assert.equal(original.headline, "Waiting in committee");
  assert.equal(rowStory({ ...bill }), original);
  const next = fixture(t, "Next Member", "enacted");
  assert.equal(rowStory(next.api.billsFor("2025")[0]).headline, "Became law");
  queries(first.conn);
  assert.equal(rowStory(bill).headline, "Waiting in committee");
});

test("representative summaries do not retain a previous database's member record", t => {
  const first = fixture(t, "First Member", "introduced");
  const person = first.api.people()[0];
  const original = repSummary(person);
  assert.equal(original.name, "First Member");
  assert.equal(repSummary({ ...person }), original);
  const next = fixture(t, "Next Member", "enacted");
  assert.equal(repSummary(next.api.people()[0]).name, "Next Member");
  queries(first.conn);
  assert.equal(repSummary(person).name, "First Member");
});
