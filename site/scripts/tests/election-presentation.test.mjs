import assert from "node:assert/strict";
import test from "node:test";
import * as ballot from "../../src/lib/ballot.ts";

test("historical ballot summaries retain challenged access and party labels", () => {
  const html = ballot.raceSentenceHtml({held:true,holder:null,status:"pending",phase:"general",others:[{name:"Alex <Example>",party:"Independent",challenged:true}]});
  assert.match(html, /ballot access challenged/);
  assert.match(html, /Independent/);
  assert.match(html, /Alex &lt;Example&gt;/);
  assert.doesNotMatch(html, /was listed on the ballot/);
});

test("unsettled primary records never become a confirmed general ballot after election day", () => {
  const html = ballot.raceSentenceHtml({held:true,holder:{name:"Member",party:null},status:"pending",phase:"primary",unsettled:true,others:[{name:"Candidate",party:null}]});
  assert.match(html,/saved primary ballot-access records/);
  assert.match(html,/ballot status was not verified/);
  assert.match(html,/nominees were not settled/);
  assert.doesNotMatch(html,/listed on the ballot/);
});

test("election phase distinguishes upcoming, election day, missing results and certified results", () => {
  assert.equal(ballot.electionStatus?.(2026, "2026-11-02").phase, "upcoming");
  assert.equal(ballot.electionStatus?.(2026, "2026-11-03").phase, "today");
  assert.equal(ballot.electionStatus?.(2026, "2026-12-30").phase, "held");
  assert.equal(ballot.electionStatus?.(2026, "2027-01-04").phase, "held");
  assert.equal(ballot.electionStatus?.(2026, "2026-12-30", true).phase, "certified");
  assert.match(ballot.electionStatus?.(2026, "2026-12-30").description ?? "", /not.*collected/i);
  assert.equal(ballot.electionStatus?.(2028, "2027-01-04").date, "2028-11-07");
});

test("a past ballot is a dated record and never a statement of a winner", () => {
  assert.equal(ballot.ballotLabel?.({kind:"on-ballot",year:2026}, "2026-12-30"), "Listed on the 2026 ballot");
  assert.equal(ballot.ballotLabel?.({kind:"on-ballot",year:2026}, "2026-10-01"), "On the 2026 ballot");
  assert.equal(ballot.ballotLabel?.({kind:"pending",year:2026}, "2027-01-04"), "2026 ballot status not collected");
});

test("past race wording preserves candidates without claiming an outcome or current incumbency", () => {
  const result=ballot.raceSentenceHtml({holder:{name:"Dana",party:"Democratic"},status:"on-ballot",others:[{name:"Riley",party:"Republican"}],phase:"general",held:true});
  assert.match(result, /Dana.*Riley/);
  assert.match(result, /listed.*ballot/i);
  assert.doesNotMatch(result, /faces|is running|won|incumbent/i);
});
