import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import Database from "better-sqlite3";
import { queries } from "./database.mjs";
import { homeActivityData } from "../../src/lib/homeActivityData.ts";
import { selectHomeActivity } from "../../src/lib/homeActivity.ts";
process.env.BUILD_SESSIONS = "2025";

test("home votes filter future and unbuilt sessions before the preview limit", () => {
  const conn = new Database(":memory:");
  conn.exec(readFileSync(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8"));
  conn.exec(`INSERT INTO people(id,name,chamber,district,current_role) VALUES ('p','Member','lower',14,'Representative');
    INSERT INTO sessions(id,identifier) VALUES ('2025','2025'),('2009','2009');
    INSERT INTO bills(id,session_id,identifier,source) VALUES ('eligible','2025','AB 1','openstates'),('unbuilt','2009','AB 2','openstates');
    INSERT INTO vote_events(id,bill_id,date) VALUES ('eligible','eligible','2026-01-01');
    INSERT INTO vote_records(vote_event_id,person_id,option) VALUES ('eligible','p','yes');`);
  for (let i=0;i<40;i++) {
    conn.prepare('INSERT INTO vote_events(id,bill_id,date) VALUES (?,?,?)').run(`excluded-${i}`,i%2?'unbuilt':'eligible',i%2?'2026-02-01':'2027-01-01');
    conn.prepare('INSERT INTO vote_records(vote_event_id,person_id,option) VALUES (?,?,?)').run(`excluded-${i}`,'p','yes');
  }
  queries(conn);
  assert.deepEqual(homeActivityData('2026-12-28').districts['assembly-14'].rows.map(r=>r.id),['vote:p:eligible']);
  conn.close();
});

test("home receipts stay with the verified recipient and aggregate donor identities", () => {
  const conn = new Database(":memory:");
  conn.exec(readFileSync(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8"));
  conn.exec(`INSERT INTO people(id,name) VALUES ('p','Member'),('other','Other');
    INSERT INTO contributions(id,person_id,committee_entity_id,date,amount,from_name) VALUES
    (1,'p',10,'2026-01-02',20,'Private donor'),(2,'p',10,'2026-01-02',30,'Second donor'),
    (3,'other',20,'2026-01-03',100,'Another'),(4,'p',10,'2027-01-01',200,'Future');`);
  const rows = queries(conn).campaignReceiptDays('p','2026-12-28');
  assert.equal(rows.length,1);
  assert.equal(rows[0].amount,50);
  assert.equal(rows[0].count,2);
  assert.equal(rows[0].committee_entity_id,10);
  assert.doesNotMatch(JSON.stringify(rows),/donor|from_name|Another/);
  conn.close();
});

test("local selection filters before limiting, deduplicates and never falls back to unrelated districts", () => {
  const r=(id,kind,date)=>({id,kind,date,title:id,detail:'',href:'/'});
  const money=r('money','money','2026-01-01');
  const votes=Array.from({length:10},(_,i)=>r(`vote-${i}`,'legislation','2026-02-01'));
  const data={statewide:[r('unrelated','money','2026-03-01')],districts:{
    'assembly-14':{rows:[...votes,money]},'senate-5':{rows:[money]}},cities:{greenbay:{rows:[r('meeting','meetings','2026-04-01')]}}};
  assert.deepEqual(selectHomeActivity(data,{ad:14,sd:5},'','area','money').map(r=>r.id),['money']);
  assert.equal(selectHomeActivity(data,{ad:99,sd:33},'','area','all').length,0);
  assert.equal(selectHomeActivity(data,null,'greenbay','area','meetings')[0].id,'meeting');
  assert.equal(selectHomeActivity(data,null,'','statewide','all')[0].id,'unrelated');
});

test("common home data excludes restricted sources and private donor fields", () => {
  const conn = new Database(":memory:");
  conn.exec(readFileSync(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8"));
  conn.exec(`INSERT INTO people(id,name,chamber,district,current_role) VALUES ('p','Member','lower',14,'Representative');
    INSERT INTO sessions(id,identifier) VALUES ('2025','2025');
    INSERT INTO bills(id,session_id,identifier,source,latest_action_date) VALUES ('restricted','2025','AB 999','legiscan','2026-01-01');
    INSERT INTO actions(bill_id,date,description) VALUES ('restricted','2026-01-01','Restricted text');
    INSERT INTO contributions(id,person_id,committee_entity_id,date,amount,from_name) VALUES (1,'p',10,'2026-01-02',25,'Private donor');`);
  queries(conn);
  const data=homeActivityData('2026-12-28');
  assert.doesNotMatch(JSON.stringify(data),/Restricted text|AB 999|Private donor|from_name/);
  assert.equal(data.districts['assembly-14'].rows[0].kind,'money');
  assert.equal(data.districts['assembly-14'].moneyCovered,true);
  conn.close();
});

test("personal bill updates require attributed sponsorship and exportable built-session records", () => {
  const conn = new Database(":memory:");
  conn.exec(readFileSync(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8"));
  conn.exec(`INSERT INTO people(id,name) VALUES ('p','Member');
    INSERT INTO sessions(id,identifier) VALUES ('2025','2025'),('2009','2009');
    INSERT INTO bills(id,session_id,identifier,source,latest_action_date) VALUES
    ('yes','2025','AB 1','openstates','2026-01-01'),('restricted','2025','AB 2','legiscan','2026-01-02'),
    ('unrelated','2025','AB 3','openstates','2026-01-03'),('old','2009','AB 1','openstates','2009-01-01'),
    ('future','2025','AB 4','openstates','2028-01-01');
    INSERT INTO sponsorships(bill_id,person_id,name) VALUES
    ('yes','p','Member'),('restricted','p','Member'),('old','p','Member'),('future','p','Member');`);
  assert.deepEqual(queries(conn).sponsoredActivity('p','2026-12-28').map(r=>r.id),['yes']);
  conn.close();
});
