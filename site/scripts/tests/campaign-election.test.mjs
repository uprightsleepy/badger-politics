import assert from "node:assert/strict";
import test from "node:test";

const identity = (candidate, entity_id, cycle = 2026) => ({candidate, entity_id, cycle, office:"Wisconsin governor"});

test("governor outcome labels use the certified result for the exact candidate and cycle", async () => {
  const mod = await import("../../src/lib/campaignElection.ts").catch(() => ({}));
  assert.equal(typeof mod.campaignElectionResult, "function", "certified campaign lookup exists");
  const crowley = mod.campaignElectionResult(identity("David Crowley",16295));
  const tiffany = mod.campaignElectionResult(identity("Tom Tiffany",16621));
  assert.equal(crowley.elected,true);
  assert.equal(tiffany.elected,false);
  for (const result of [crowley,tiffany]) {
    assert.equal(result.election_date,"2026-11-03");
    assert.equal(result.certified_date,"2026-11-30");
    assert.equal(new URL(result.source_url).hostname,"elections.wi.gov");
    assert.match(result.source_url,/Canvass%20Statements_Signed\.pdf$/);
  }
});

test("a different year, office, identity, or unknown campaign never borrows a victory", async () => {
  const mod = await import("../../src/lib/campaignElection.ts").catch(() => ({}));
  assert.equal(typeof mod.campaignElectionResult,"function");
  for (const candidate of [
    identity("David Crowley",16295,2024),
    identity("David Crowley",16295,2028),
    identity("David Crowley",99999),
    identity("David C. Crowley",16295),
    {...identity("David Crowley",16295),office:"U.S. House"},
    identity("Unknown Candidate",12345),
  ]) assert.equal(mod.campaignElectionResult(candidate),null);
});
