import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import Database from "better-sqlite3";
import { queries } from "./database.mjs";

const schema = await readFile(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8");

test("sitting-member money summaries survive turnover without losing historical receipts or donor URLs", t => {
  const conn = new Database(":memory:");
  t.after(() => conn.close());
  conn.exec(schema);
  conn.exec(`INSERT INTO people (id,name,current_role,party,chamber,district) VALUES
    ('former','Former Member',NULL,'Democratic','lower',1),
    ('current','Current Member','Representative','Republican','lower',1),
    ('governor','Governor','Governor',NULL,NULL,NULL);
    INSERT INTO person_terms (person_id,chamber,start,end) VALUES
    ('former','lower','2025-01-01','2026-12-31'),
    ('current','lower','2027-01-01',NULL);
    INSERT INTO contributions (person_id,committee_entity_id,date,amount,from_entity_id,from_name,from_type,occupation) VALUES
    ('former',99,'2026-06-01',2000,1,'Shared PAC','Registrant',NULL),
    ('former',99,'2026-06-01',3000,2,'Historical PAC','Registrant',NULL),
    ('former',99,'2026-06-01',999,3,'Individual','Individual','Former occupation'),
    ('current',100,'2024-12-31',50,1,'Shared PAC','Registrant',NULL),
    ('current',100,'2027-01-01',100,1,'Shared PAC','Registrant',NULL),
    ('current',100,'2027-01-01',25,3,'Individual','Individual','Current occupation'),
    ('current',100,'2027-01-01',-5,3,'Individual','Individual','Current occupation'),
    ('governor',101,'2027-01-01',500,1,'Shared PAC','Registrant',NULL);`);
  const db = queries(conn);
  const bounds = { start: "2024-01-01", end: "2028-12-31", inOffice: 0 };
  const result = db.moneyOverview(bounds);
  assert.equal(result.total, 170);
  assert.equal(result.n, 4);
  assert.equal(result.sitting, 1);
  assert.equal(result.covered, 1);
  assert.equal(result.individualTotal, 20);
  assert.equal(result.smallDollarTotal, 20);
  assert.equal(result.committeeTotal, 150);
  assert.deepEqual(result.topLegislators.map(r => r.id), ["current"]);
  assert.deepEqual(result.topOccupations.map(r => [r.occupation,r.total]), [["Current occupation",20]]);
  assert.deepEqual(result.byParty, [{ party: "Republican", total: 170, legislators: 1 }]);
  assert.equal(result.widestCommittees[0].recipients, 1);
  assert.equal(result.topCommittees[0].total, 150);
  assert.equal(db.moneyOverview({ ...bounds, inOffice: 1 }).total, 120);
  assert.equal(db.moneyOverview({ start: "2029-01-01", inOffice: 0 }).n, 0);
  const donor = db.donorCommitteeFor(1,bounds);
  assert.equal(donor.summary.total, 150);
  assert.equal(donor.summary.recipients, 1);
  assert.deepEqual(donor.recipients.map(r => r.id), ["current"]);
  assert.deepEqual(donor.byParty, [{ party: "Republican", total: 150, legislators: 1 }]);
  assert.deepEqual(db.donorCommitteesFor(bounds).map(r => r.entityId), [1]);
  assert.equal(db.hasDonorPage(2), true, "a historical donor keeps its URL after its recipients leave office");
  assert.equal(db.donorCommitteeFor(2,bounds).summary, null);
  assert.deepEqual(db.donorCommitteeFor(2,bounds).recipients, []);
  assert.equal(db.moneyFor("former",bounds).total, 5999);
  assert.equal(db.moneyFor("former",{ ...bounds, inOffice: 1 }).total, 5999);
  assert.equal(conn.prepare("SELECT COUNT(*) n FROM contributions").get().n, 8);
});
