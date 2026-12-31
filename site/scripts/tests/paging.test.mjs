import assert from "node:assert/strict";
import test from "node:test";
import { yearPageStarts, pageBounds, pageCount, PER_PAGE, FEDERAL_VOTES_PER_PAGE, preferRegularSession } from "../../src/lib/paging.ts";

test("record pages are bounded, retain every row, and handle an empty list", () => {
  assert.equal(PER_PAGE, 50);
  assert.equal(FEDERAL_VOTES_PER_PAGE, 50);
  assert.deepEqual(pageBounds(1, 0), {first: 0, last: 0});
  const rows = Array.from({length: 287}, (_, i) => i);
  const pages = Array.from({length: pageCount(rows.length)}, (_, i) => rows.slice(i * PER_PAGE, (i + 1) * PER_PAGE));
  assert.deepEqual(pages.flat(), rows);
  assert.ok(pages.every(p => p.length <= 50));
  assert.deepEqual(pageBounds(6, 287), {first: 251, last: 287});
});
test("prefer the latest available regular session while retaining special sessions", () => {
  const rows = [{id:"2026s1"},{id:"2025"},{id:"2023"},{id:"2023s1"}];
  assert.deepEqual(preferRegularSession(rows).map(s => s.id), ["2025","2026s1","2023","2023s1"]);
  assert.equal(rows[0].id, "2026s1");
  assert.deepEqual(preferRegularSession([{id:"2026s1"}]), [{id:"2026s1"}]);
});

test("year jumps are empty without votes", () => {
  assert.deepEqual(yearPageStarts([]), []);
});

for (const [n, page] of [[49, 1], [50, 2], [51, 2]]) {
  test(`a year after ${n} votes starts on page ${page}`, () => {
    assert.deepEqual(yearPageStarts([{ year: "2026", n }, { year: "2025", n: 1 }]), [
      { year: "2026", page: 1 },
      { year: "2025", page },
    ]);
  });
}

test("years can share a page and span several pages without changing input order", () => {
  const counts = Object.freeze([
    Object.freeze({ year: "2026", n: 49 }),
    Object.freeze({ year: "2025", n: 3 }),
    Object.freeze({ year: "2024", n: 100 }),
    Object.freeze({ year: "2023", n: 1 }),
  ]);
  assert.deepEqual(yearPageStarts(counts), [
    { year: "2026", page: 1 },
    { year: "2025", page: 1 },
    { year: "2024", page: 2 },
    { year: "2023", page: 4 },
  ]);
});

test("every year jump reaches its first vote with a supplied page size", () => {
  const counts = [{ year: "2026", n: 3 }, { year: "2025", n: 4 }, { year: "2024", n: 1 }];
  const votes = counts.flatMap(({ year, n }) =>
    Array.from({ length: n }, (_, i) => ({ id: `${year}-${i}`, year })),
  );
  const pages = [votes.slice(0, 3), votes.slice(3, 6), votes.slice(6, 9)];
  const jumps = yearPageStarts(counts, 3);
  assert.deepEqual(jumps, [
    { year: "2026", page: 1 },
    { year: "2025", page: 2 },
    { year: "2024", page: 3 },
  ]);
  for (const { year, page } of jumps) {
    assert.ok(pages[page - 1].some((vote) => vote.id === `${year}-0`));
    assert.ok(pages.slice(0, page - 1).flat().every((vote) => vote.year !== year));
  }
});
