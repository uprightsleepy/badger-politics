import assert from "node:assert/strict";
import test from "node:test";

test("plain-language queries find related official subjects without substring false positives", async () => {
  const { matchesSubject } = await import("../../src/lib/subjectSearch.ts");
  for (const [query, subject] of [
    ["rent", "Landlord and tenant"], [" RENT! ", "Landlord and tenant"],
    ["daycare", "Day care"], ["child care", "Day care"],
    ["car insurance", "Insurance: Motor vehicle"], ["guns", "Firearms and dangerous weapons"],
    ["health insurance", "Insurance: Health"], ["Medicaid", "Medical assistance"],
  ]) assert.equal(matchesSubject(query, subject), true, `${query} → ${subject}`);
  for (const [query, subject] of [
    ["rent", "Lieutenant Governor"], ["rent", "Current law"],
    ["car insurance", "Insurance: Health"], ["scar", "Insurance: Motor vehicle"],
    ["", "Day care"], ["!!!", "Day care"], ["rental scam", "Landlord and tenant"],
  ]) assert.equal(matchesSubject(query, subject), false, `${query} excludes ${subject}`);
});
