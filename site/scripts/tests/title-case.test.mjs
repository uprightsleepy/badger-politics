import assert from "node:assert/strict";
import test from "node:test";

test("Title Case keeps minor words lowercase and preserves names and abbreviations", async () => {
  const mod = await import("../../src/lib/titleCase.ts").catch(() => ({}));
  assert.equal(typeof mod.titleCase, "function");
  const cases = [
    ["Bills by subject", "Bills by Subject"],
    ["house roll call 381", "House Roll Call 381"],
    ["senate roll call 333", "Senate Roll Call 333"],
    ["Wisconsin housing bills and tenant legislation", "Wisconsin Housing Bills and Tenant Legislation"],
    ["What do you want to know about?", "What Do You Want to Know About?"],
    ["PFAS, API and AB 1", "PFAS, API and AB 1"],
    ["McDonald’s campaign: where it comes from", "McDonald’s Campaign: Where It Comes From"],
    ["Who's behind it", "Who's Behind It"],
    ["Out-of-state donors", "Out-of-State Donors"],
    ["", ""],
  ];
  for (const [input, expected] of cases) {
    assert.equal(mod.titleCase(input), expected);
    assert.equal(mod.titleCase(expected), expected, "idempotent");
  }
});
