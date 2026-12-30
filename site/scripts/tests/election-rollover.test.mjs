import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import Database from "better-sqlite3";
import { queries } from "./database.mjs";

const schema = await readFile(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8");

test("2027 upcoming elections preserve the 2026 races of former members", (t) => {
  const conn = new Database(":memory:");
  t.after(() => conn.close());
  conn.exec(schema);
  conn.exec(`INSERT INTO people (id,name,chamber,district,current_role,party) VALUES
    ('old','Old Member','lower',7,'Former Representative','Democratic'),
    ('new','New Member','lower',7,'Representative','Democratic'),
    ('same','Returning Member','lower',8,'Representative','Democratic');
    INSERT INTO elections VALUES
    ('old',2026,'State Assembly',7,1,1,'[]','wec'),
    ('new',2028,'State Assembly',7,NULL,1,NULL,'manual'),
    ('same',2026,'State Assembly',8,1,1,'[]','wec'),
    ('same',2028,'State Assembly',8,NULL,1,NULL,'manual');
    INSERT INTO meta VALUES ('wec_cycle','2026'),('elections_cycle','2028');`);
  const db = queries(conn);
  assert.deepEqual(db.races2026().map((p) => p.id).sort(), ["old", "same"]);
  assert.equal(db.election2026For("old").on_ballot, 1);
  assert.equal(db.election2026For("new"), undefined);
  assert.equal(db.electionFor("old"), undefined);
  assert.equal(db.electionFor("same").cycle_year, 2028);
  assert.equal(db.electionFor("same").on_ballot, null);
  assert.equal(db.electionFor("new").cycle_year, 2028);
});
