import test from "node:test";
import assert from "node:assert/strict";
import { agendaHtml } from "../../src/lib/calendarAgenda.ts";
test("agenda keeps dates, times, places and safe official links in month order", () => {
  const html=agendaHtml({"2027-01-06":[{type:"hearing",label:"Health & Care",detail:"10 AM · Room 411",url:"https://example.org/notice"}],"2027-01-05":[{type:"council",label:"<Council>",url:"javascript:x"}],"2026-12-30":[{type:"election",label:"Excluded"}]},"2027-01");
  assert.ok(html.indexOf('2027-01-05') < html.indexOf('2027-01-06'));
  assert.ok(html.includes('10 AM · Room 411'));
  assert.ok(html.includes('https://example.org/notice'));
  assert.ok(html.includes('&lt;Council&gt;'));
  assert.ok(!html.includes('javascript:') && !html.includes('Excluded'));
  assert.match(agendaHtml({},"2027-01"),/saved records/);
});
