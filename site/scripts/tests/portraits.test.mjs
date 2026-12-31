import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import { createHash } from "node:crypto";
import test from "node:test";

const { portraitSrc } = await import("../../src/lib/portraits.ts").catch(() => ({}));
const official = "https://docs.legis.wisconsin.gov/2023/legislators/senate/2560.jpg";

test("an existing senator portrait loads from a content-addressed local image", () => {
  assert.equal(typeof portraitSrc, "function");
  assert.match(portraitSrc(official), /^\/portraits\/[a-f0-9]{64}\.webp$/);
});

test("portrait lookup preserves missing and unmatched sources without guessing another identity", () => {
  assert.equal(typeof portraitSrc, "function");
  for (const src of [null, undefined, "", "/existing.webp", official + "?changed=1",
    official.replace("2560", "999999"), official.replace("docs.legis.wisconsin.gov", "example.org")]) {
    assert.equal(portraitSrc(src), src);
  }
});

test("every bundled portrait has exact source provenance and an immutable filename matching its bytes", async () => {
  const manifest = JSON.parse(await readFile(new URL("../../src/data/portraits.json", import.meta.url), "utf8"));
  const files = new Set();
  assert.ok(manifest[official]);
  for (const [source, entry] of Object.entries(manifest)) {
    assert.match(entry.source, /^https:\/\/docs\.legis\.wisconsin\.gov\/\d{4}\/legislators\/(assembly|senate)\/\d+\.jpg$/);
    if (source !== entry.source) {
      assert.match(source, /^https:\/\/s3\.amazonaws\.com\/ballotpedia-api4\/files\/thumbs\//);
      assert.equal(entry.basis, "https://docs.legis.wisconsin.gov/2025/legislators/senate");
      assert.equal(entry.names.length, 1, "a replacement requires a uniquely named official roster portrait");
    }
    assert.match(entry.sourceSha256, /^[a-f0-9]{64}$/);
    assert.ok(entry.width > 0 && entry.width <= 240 && entry.height > 0 && entry.height <= 320);
    const bytes = await readFile(new URL(`../../public${entry.src}`, import.meta.url));
    const hash = createHash("sha256").update(bytes).digest("hex");
    assert.equal(entry.src, `/portraits/${hash}.webp`);
    assert.equal(bytes.toString("ascii", 0, 4), "RIFF");
    assert.equal(bytes.toString("ascii", 8, 12), "WEBP");
    assert.ok(bytes.length < 100000, "portrait stays small for directory and mobile views");
    files.add(`${hash}.webp`);
  }
  assert.deepEqual((await readdir(new URL("../../public/portraits/", import.meta.url))).sort(), [...files].sort());
  const config = JSON.parse(await readFile(new URL("../../../firebase.json", import.meta.url), "utf8"));
  assert.ok(config.hosting.headers.some(rule => rule.source === "/portraits/**" &&
    rule.headers.some(h => h.key === "Cache-Control" && h.value === "public, max-age=31536000, immutable")));
});
