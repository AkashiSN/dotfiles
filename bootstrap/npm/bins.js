// <prefix>/package.json の dependencies に書いたパッケージの bin を、1 行 1 つ
// 「コマンド名<TAB><prefix からの相対パス>」で出す。bootstrap/23-shared-npm.sh がラッパーを作るのに使う。
// 使い方: node bins.js <prefix>
const fs = require("node:fs");
const path = require("node:path");

function readJson(file) {
  return JSON.parse(fs.readFileSync(file, "utf8"));
}

function bins(prefix) {
  const deps = Object.keys(readJson(path.join(prefix, "package.json")).dependencies || {});
  const out = [];
  for (const name of deps) {
    const dir = path.posix.join("node_modules", name);
    const bin = readJson(path.join(prefix, dir, "package.json")).bin;
    const entries = typeof bin === "string" ? [[name.split("/").pop(), bin]] : Object.entries(bin || {});
    if (entries.length === 0) {
      throw new Error(`${name} は bin を持たない`);
    }
    for (const [cmd, rel] of entries) {
      out.push([cmd, path.posix.normalize(path.posix.join(dir, rel))]);
    }
  }
  return out.sort((a, b) => a[0].localeCompare(b[0]));
}

if (require.main === module) {
  for (const [cmd, rel] of bins(process.argv[2])) {
    process.stdout.write(`${cmd}\t${rel}\n`);
  }
}

module.exports = { bins };
