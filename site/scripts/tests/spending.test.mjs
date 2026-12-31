import assert from "node:assert/strict";
import test from "node:test";
import { filterFilings, filingHtml, FILING_PAGE_SIZE } from "../../src/lib/spending.ts";

const row = {id: 100, date: "2026-10-01", amount: 1234.56, stance: "FOR", filer_entity_id: 1,
  filer_name: "Civic Group", related_name: "Avery", related_office: "Governor", related_district: null,
  filer_type: null, other_name: null, purpose: null, report_id: null, report_name: null};
test("global filing filters combine across all pages and retain source order", () => {
  const rows = Array.from({length: 134}, (_, i) => ({...row, id: i + 1}));
  assert.equal(FILING_PAGE_SIZE, 50);
  assert.deepEqual(filterFilings(rows, {q: "134", stance: "for", from: "2026-10-01", to: "2026-10-01", group: "civic", candidate: "avery"}).map(r => r.id), [134]);
  assert.equal(filterFilings(rows, {stance: "against"}).length, 0);
  assert.equal(filterFilings(rows, {from: "2026-10-02"}).length, 0);
  assert.equal(filterFilings(rows, {to: "2026-09-30"}).length, 0);
  assert.equal(filterFilings(rows, {q: "civic governor"}).length, 134);
  assert.deepEqual(filterFilings(rows, {}), rows);
});
test("filings preserve IDs and safe provenance with absent optional fields", () => {
  const html = filingHtml({...row, filer_name: '<script>alert("x")</script>'});
  assert.ok(html.includes('data-filing-id="100"'));
  assert.ok(html.includes('2026-10-01'));
  assert.ok(html.includes('/registrant/1'));
  assert.ok(html.includes('Not named in filing'));
  assert.ok(!html.includes('/report/'));
  assert.ok(!html.includes('<script>'));
  assert.ok(filingHtml({...row, report_id: 23, report_name: 'Annual & Final'}).includes('Annual &amp; Final'));
});

test("filing amounts retain cents and the sign of refunds", () => {
  assert.ok(filingHtml(row).includes("$1,234.56"));
  assert.ok(filingHtml({...row, amount: -1234.56}).includes("-$1,234.56"));
  assert.ok(filingHtml({...row, amount: 0}).includes("$0.00"));
});
