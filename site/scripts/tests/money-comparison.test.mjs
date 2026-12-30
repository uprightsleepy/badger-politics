import assert from "node:assert/strict";
import test from "node:test";

const load = async () => {
  const mod = await import("../../src/lib/moneyComparison.ts").catch(() => ({}));
  assert.equal(typeof mod.moneyBarWidths, "function", "money comparison scale exists");
  return mod.moneyBarWidths;
};

test("dollar rankings share a zero-based scale across visible and expanded rows", async () => {
  const widths = await load();
  assert.deepEqual(widths([200, 100, 50, 0]), [100, 50, 25, 0]);
  assert.deepEqual(widths([0.25, 0.125]), [100, 50]);
});

test("recipient reach uses all sitting legislators as its denominator", async () => {
  const widths = await load();
  const result = widths([44, 33, 0], 132);
  assert.ok(Math.abs(result[0] - 100 / 3) < 1e-10);
  assert.deepEqual(result.slice(1), [25, 0]);
});

test("invalid or signed comparisons keep figures without misleading bars", async () => {
  const widths = await load();
  for (const values of [[], [0, 0], [100, -10], [NaN], [Infinity]]) {
    assert.equal(widths(values), null);
  }
  for (const maximum of [0, -1, NaN, Infinity, 9]) {
    assert.equal(widths([10], maximum), null);
  }
});

test("donut segments preserve each source share and fill exactly one whole", async () => {
  const mod = await import("../../src/lib/moneyComparison.ts");
  assert.equal(typeof mod.moneyDonutSegments,"function");
  const segments=mod.moneyDonutSegments([28,70,2],100);
  for(const [i,expected] of [[0,[28,0]],[1,[70,28]],[2,[2,98]]]) {
    assert.ok(Math.abs(segments[i].share-expected[0])<1e-10);
    assert.ok(Math.abs(segments[i].offset-expected[1])<1e-10);
  }
  assert.deepEqual(mod.moneyDonutSegments([100],100),[{share:100,offset:0}]);
  for(const [parts,total] of [[[20,30],100],[[70,40],100],[[100,-10],90],[[0],0],[[Infinity],Infinity]]) {
    assert.equal(mod.moneyDonutSegments(parts,total),null,'only a valid complete total becomes a pie');
  }
});
