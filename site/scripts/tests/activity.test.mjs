import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import Database from "better-sqlite3";
import { queries } from "./database.mjs";
process.env.BUILD_SESSIONS = "2025";

test("activity groups bill days, preserves dates, excludes future and unbuilt sessions", () => {
  const conn = new Database(":memory:");
  conn.exec(readFileSync(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8"));
  conn.exec(`INSERT INTO sessions(id,identifier) VALUES ('2025','2025'),('2009','2009');
    INSERT INTO bills(id,session_id,identifier,title,source) VALUES
    ('b','2025','AB 1','Schools','openstates'),('old','2009','AB 2','Old','openstates');
    INSERT INTO actions(bill_id,date,description) VALUES
    ('b','2026-01-01','Introduced'),('b','2026-01-01','Referred'),
    ('b','2027-01-01','Future'),('old','2009-01-01','Old');`);
  conn.exec(`INSERT INTO vote_events(id,bill_id,date,motion,result,yes_count,no_count) VALUES
    ('v','b','2026-01-02','Passage','passed',60,30);`);
  const db = queries(conn);
  const rows = db.governmentActivity('2026-12-28');
  assert.equal(rows.length, 2);
  assert.equal(rows[0].date, '2026-01-02');
  assert.match(rows[0].detail, /60 yes, 30 no/);
  assert.match(rows[1].detail, /Introduced/);
  assert.match(rows[1].detail, /Referred/);
  assert.equal(rows[0].href, '/bills/2025/ab1/');
  conn.close();
});

test("history includes only Wisconsin federal votes and keeps unknown tallies unknown", () => {
  const conn = new Database(":memory:");
  conn.exec(readFileSync(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8"));
  conn.exec(`INSERT INTO sessions(id,identifier) VALUES ('2025','2025');
    INSERT INTO bills(id,session_id,identifier) VALUES ('b','2025','AB 1');
    INSERT INTO vote_events(id,bill_id,date,source) VALUES ('v','b','2026-01-01','legiscan');
    INSERT INTO federal_votes(id,congress,session,chamber,number,date,yeas,nays,source_url) VALUES
    ('wi',119,2,'senate',1,'2026-02-01',70,30,'https://senate.gov/1'),
    ('house',119,2,'house',381,'2026-02-02',70,30,'https://clerk.house.gov/381'),
    ('other',119,2,'house',2,'2026-03-01',70,30,'https://clerk.house.gov/2');
    UPDATE federal_votes SET title='to preserve PFAS and iPhone wording' WHERE id='house';
    INSERT INTO federal_vote_records(vote_id,member_id,state,last_name,vote_cast) VALUES ('wi','x','WI','Example','Yea'),('house','z','WI','Example','Yea'),('other','y','IL','Other','Yea');`);
  const rows = queries(conn).governmentActivity('2026-12-28');
  assert.equal(rows.length, 3);
  assert.equal(rows[0].id, 'federal:house');
  assert.equal(rows[0].title, 'House Roll Call 381: to preserve PFAS and iPhone wording');
  assert.equal(rows[1].title, 'Senate Roll Call 1: Vote');
  assert.equal(rows[2].source, 'legiscan');
  assert.match(rows[2].detail, /not recorded yes/);
  conn.close();
});

test("campaign summaries aggregate individuals without exposing donor fields", () => {
  const conn = new Database(":memory:");
  conn.exec(readFileSync(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8"));
  conn.exec(`INSERT INTO people(id,name) VALUES ('p','Representative');
    INSERT INTO contributions(id,person_id,committee_entity_id,date,amount,from_name) VALUES
    (1,'p',1,'2026-01-01',20,'Private name'),(2,'p',1,'2026-01-01',30,'Another name'),
    (3,'p',1,'2028-01-01',100,'Future');`);
  const rows = queries(conn).recentCampaignReceipts('2026-12-28');
  assert.equal(rows.length, 1);
  assert.equal(rows[0].amount, 50);
  assert.equal(rows[0].count, 2);
  assert.doesNotMatch(JSON.stringify(rows), /Private name|Another name|from_name/);
  conn.close();
});
