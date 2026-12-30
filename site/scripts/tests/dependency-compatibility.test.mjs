import assert from "node:assert/strict";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { parse } from "parse5";
import { optimize } from "svgo";

const require = createRequire(import.meta.url);
const firebaseRequire = createRequire(require.resolve("firebase-tools/package.json"));

// These callers cross the scoped security overrides documented in docs/dependencies.md.
test("SVG optimization preserves descendant and sibling CSS styling", () => {
  const source = `<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40">
    <style>g > rect.mark {fill:red} rect.mark + circle {fill:blue}</style>
    <g><rect class="mark" width="10" height="10"/><circle cx="20" cy="20" r="5"/></g>
  </svg>`;
  const result = optimize(source, { plugins: ["inlineStyles"] });
  const elements = [];
  const walk = (node) => {
    if (node.tagName) elements.push(node);
    for (const child of node.childNodes ?? []) walk(child);
  };
  walk(parse(result.data));
  const attrs = (name) => Object.fromEntries(
    elements.find((node) => node.tagName === name).attrs.map(({ name, value }) => [name, value]),
  );
  assert.equal(attrs("rect").style, "fill:red");
  assert.equal(attrs("circle").style, "fill:blue");
  assert.equal(attrs("svg").width, "40");
  assert.throws(() => optimize("<svg><g></svg>"));
});

test("archive file matching preserves nested files and exclusion patterns", async (t) => {
  const root = await mkdtemp(join(tmpdir(), "bp-archive-compat-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  await mkdir(join(root, "nested"));
  await writeFile(join(root, "index.html"), "public page");
  await writeFile(join(root, "nested/page.html"), "nested page");
  await writeFile(join(root, "nested/private.json"), "excluded fixture");
  const archiverRequire = createRequire(firebaseRequire.resolve("archiver"));
  const { file } = archiverRequire("archiver-utils");
  const files = file.expand({ cwd: root, nodir: true }, ["**/*", "!**/*.json"]);
  assert.deepEqual(files.map((name) => name.replaceAll("\\", "/")).sort(),
    ["index.html", "nested/page.html"]);
});

test("Firebase's OpenAPI controller loader retains recursive matching", async (t) => {
  const root = await mkdtemp(join(tmpdir(), "bp-controller-compat-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  await mkdir(join(root, "nested"));
  await writeFile(join(root, "root.cjs"), "module.exports = { value: 1 };");
  await writeFile(join(root, "nested/index.cjs"), "module.exports = { value: 2 };");
  await writeFile(join(root, "ignored.json"), "{}");
  const exegesisRequire = createRequire(firebaseRequire.resolve("exegesis"));
  const { loadControllersSync } = exegesisRequire("./controllers/loadControllers.js");
  const controllers = loadControllersSync(root, "**/*.cjs");
  assert.equal(controllers.root.value, 1);
  assert.equal(controllers.nested.value, 2);
  assert.equal(controllers["ignored.json"], undefined);
});
