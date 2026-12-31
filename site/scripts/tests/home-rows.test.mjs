import test from "node:test";
import assert from "node:assert/strict";
import { homeRowsHtml } from "../../src/lib/homeRows.ts";
test("date groups retain each entry and separate exact money from votes", () => {
  const base={date:"2026-12-28",title:"A < B",detail:"Records & coverage",href:"/money/"};
  const html=homeRowsHtml([{...base,id:"m",kind:"money",amount:1234.56},{...base,id:"v",kind:"legislation"},{...base,id:"c",date:"2026-12-27",kind:"meetings",href:"javascript:alert(1)"}]);
  assert.equal((html.match(/data-home-day/g)??[]).length,2);
  assert.equal((html.match(/data-home-entry=/g)??[]).length,3);
  assert.equal((html.match(/data-home-amount/g)??[]).length,1);
  assert.ok(html.includes('$1,234.56'));
  assert.ok(html.includes('A &lt; B'));
  assert.ok(!html.includes('javascript:'));
  assert.ok(html.includes('Meeting Record'));
});
