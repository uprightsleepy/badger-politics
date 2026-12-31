import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import Database from "better-sqlite3";
import { queries } from "./database.mjs";
import { CHECK_LABELS, coverage, integrityChecks, shownThrough, sourceById } from "../../src/lib/coverage.ts";

const schema = await readFile(new URL("../../../pipeline/importer/schema.sql", import.meta.url), "utf8");

function fixture(t, { retained = false, checks = null } = {}) {
  const conn = new Database(":memory:");
  t.after(() => conn.close());
  conn.exec(schema);
  conn.exec(`
    INSERT INTO sessions (id, identifier) VALUES ('2025', '2025');
    INSERT INTO meta VALUES ('imported_at', '2026-12-31T18:00:00Z');
    INSERT INTO meta VALUES ('data_through', '2026-12-18');
    INSERT INTO meta VALUES ('census_acs', '{"acs_year": 2024, "map_year": 2024}');
    INSERT INTO people (id, name, current_role, chamber, district) VALUES ('p1', 'A Member', 'Representative', 'lower', 1);
    INSERT INTO bills (id, session_id, identifier, source) VALUES ('b1', '2025', 'AB 1', 'openstates');
    INSERT INTO hearings (id, date) VALUES ('h1', '2026-11-03');
    INSERT INTO contributions (id, person_id, committee_entity_id, date, amount) VALUES (1, 'p1', 7, '2026-10-31', 50);
    INSERT INTO election_history (year, chamber, district, candidate, votes) VALUES (2024, 'lower', 1, 'X', 10);
    INSERT INTO judicial_history VALUES (2025, 'spring', 'JUSTICE OF THE SUPREME COURT', NULL, 'Y', 5, 5, 'u');
    INSERT INTO local_bodies (tenant, slug, city, name, insite_url, seats) VALUES ('milwaukee', 'milwaukee', 'Milwaukee', 'Common Council', 'https://milwaukee.legistar.com', 15);
    INSERT INTO local_events (tenant, event_id, date, insite_url) VALUES ('milwaukee', 1, '2026-12-16', 'https://milwaukee.legistar.com/m/1');
    INSERT INTO meta VALUES ('local_coverage_milwaukee', '{"since": 2008, "pending_meetings": 0, "listed_meetings": 1, "checked_at": "2026-12-30T00:00:00Z"}');
    INSERT INTO district_demographics (chamber, district, acs_year, map_year, measure, estimate, moe) VALUES ('lower', 1, 2024, 2024, 'population', 59000, 1000);
  `);
  if (retained) conn.exec("INSERT INTO meta VALUES ('finance_retained_as_of', '2026-11-30')");
  if (checks) conn.prepare("INSERT INTO meta VALUES ('integrity_checks', ?)").run(checks);
  queries(conn);
  return conn;
}

test("every source resolves with its own newest record date and count", t => {
  fixture(t);
  const byId = Object.fromEntries(coverage().map(s => [s.id, s]));
  assert.equal(byId.legislature.through, "2026-12-18");
  assert.equal(byId.legislature.count, 1);
  assert.equal(byId.hearings.through, "2026-11-03");
  assert.equal(byId.cfis.through, "2026-10-31");
  assert.equal(byId.cfis.state, "current");
  assert.equal(byId.wec.through, "2025");
  assert.equal(shownThrough(byId.wec), "2025");
  assert.equal(shownThrough(byId.cfis), "Oct 31, 2026");
  assert.equal(byId["local:milwaukee"].through, "2026-12-16");
  assert.equal(byId["local:milwaukee"].count, 1);
  assert.match(byId["local:milwaukee"].stateNote, /Coverage starts in 2008/);
  assert.equal(byId.census.through, "2024");
  assert.equal(byId.census.state, "fixed");
  assert.equal(byId.roster.through, "2026-12-31");
  assert.equal(byId.roster.throughLabel, "Roster as of");
  assert.equal(byId.roster.count, 1);
  assert.equal(byId.fec.through, null);
  assert.equal(byId.congress.state, "none");
  assert.equal(byId.congress.stateNote, "No records in this build.");
  assert.equal(byId.legiscan, undefined);
  for (const s of coverage()) assert.ok(s.anchor.startsWith("#"), `${s.id} links to its About section`);
});

test("retained finance is flagged, never shown as current", t => {
  fixture(t, { retained: true });
  const cfis = sourceById("cfis");
  assert.equal(cfis.state, "retained");
  assert.match(cfis.stateNote, /Retained from Nov 30, 2026/);
});

test("check results parse tolerantly", t => {
  fixture(t);
  assert.equal(integrityChecks(), null);
  fixture(t, { checks: "not json" });
  assert.equal(integrityChecks(), null);
  fixture(t, { checks: JSON.stringify({ checked_at: "2026-12-31T18:02:11Z", passed: true,
    checks: { vote_counts: { ok: true, issues: 0 }, something_new: { ok: false, issues: 2 } } }) });
  const parsed = integrityChecks();
  assert.equal(parsed.passed, true);
  assert.equal(parsed.checkedAt, "2026-12-31T18:02:11Z");
  assert.deepEqual(parsed.checks[0], { name: "vote_counts", label: CHECK_LABELS.vote_counts, ok: true, issues: 0 });
  assert.deepEqual(parsed.checks[1], { name: "something_new", label: "something_new", ok: false, issues: 2 });
  assert.equal(Object.keys(CHECK_LABELS).length, 12);
});
