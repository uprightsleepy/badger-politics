import assert from "node:assert/strict";
import test from "node:test";
import { fmtDate, monthYear, fmtCents } from "../../src/lib/format.ts";

test("record dates retain their calendar day and handle missing or invalid values", () => {
  for (const [input, expected] of [
    [null, ""], ["", ""], ["2024-02-29", "Feb 29, 2024"],
    ["2026-03-08", "Mar 8, 2026"], ["2027-01-01", "Jan 1, 2027"],
    ["bad-date", "Invalid Date"],
  ]) assert.equal(fmtDate(input), expected);
  assert.equal(monthYear("2026-12-31"), "Dec 2026");
  assert.equal(monthYear("2027-01-01"), "Jan 2027");
  assert.equal(monthYear("bad-date"), "Invalid Date");
});

test("financial figures retain cents, refunds, grouping and signed zero", () => {
  for (const [input, expected] of [
    [1234.56, "$1,234.56"], [-1234.56, "-$1,234.56"],
    [0, "$0.00"], [-0, "-$0.00"], [1.005, "$1.01"],
  ]) assert.equal(fmtCents(input), expected);
});
