// bins.js のテスト。実行: node --test bootstrap/npm/
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { bins } = require("./bins.js");

function prefix(pkgs, deps) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bins-"));
  fs.writeFileSync(path.join(dir, "package.json"), JSON.stringify({ dependencies: deps }));
  for (const [name, manifest] of Object.entries(pkgs)) {
    const d = path.join(dir, "node_modules", name);
    fs.mkdirSync(d, { recursive: true });
    fs.writeFileSync(path.join(d, "package.json"), JSON.stringify({ name, ...manifest }));
  }
  return dir;
}

test("object bin and string bin of top-level deps only", () => {
  const dir = prefix(
    {
      "@drawio/mcp": { bin: { "drawio-mcp": "./dist/index.js" } },
      difit: { bin: "dist/cli/index.js" },
      "dep-only": { bin: { "dep-cmd": "x.js" } },
    },
    { "@drawio/mcp": "1.0.0", difit: "1.0.0" },
  );
  assert.deepEqual(bins(dir), [
    ["difit", "node_modules/difit/dist/cli/index.js"],
    ["drawio-mcp", "node_modules/@drawio/mcp/dist/index.js"],
  ]);
});

test("string bin of scoped package uses the name without scope", () => {
  const dir = prefix({ "@mermaid-js/mermaid-cli": { bin: "./src/cli.js" } }, { "@mermaid-js/mermaid-cli": "1.0.0" });
  assert.deepEqual(bins(dir), [["mermaid-cli", "node_modules/@mermaid-js/mermaid-cli/src/cli.js"]]);
});

test("dependency without bin is an error", () => {
  const dir = prefix({ nobin: {} }, { nobin: "1.0.0" });
  assert.throws(() => bins(dir), /nobin/);
});
