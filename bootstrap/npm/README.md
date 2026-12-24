# npm の CLI（共有ストアの npm-global）

root が `bootstrap/23-shared-npm.sh` で `$SHARED_ROOT/npm-global/<key>` に入れる npm の CLI。版は `package.json` に完全一致で書き、推移的な依存まで `package-lock.json` で固定する。どちらも Renovate が上げる（`docs/renovate-cheatsheet.md`）。

| パッケージ | コマンド | 用途 |
| --- | --- | --- |
| `difit` | `difit` | ブラウザで差分を読む diff ビューア（herdr の `<prefix> d` から herdr-difit 経由で起動） |
| `cf` | `cf` / `cloudflare` | Cloudflare の公式 CLI。どのディレクトリからでもログイン（`cf auth login`）や D1 などの操作に使う。公式の配布は npm だけ。プロジェクトが devDependencies で版を固定しているときは `npx cf` でそちらを使う |
| `cline` | `cline` | Cline CLI。VS Code 拡張と同じエージェントを端末で動かす。公式の配布は npm だけ |

パッケージを足すときは `package.json` の `dependencies` に版を完全一致で書き、このディレクトリで lockfile を作り直す。

```sh
npm install --package-lock-only --ignore-scripts
```

`.npmrc` は lockfile を作り直すときだけ読む（resolved を npmjs の URL にし、公開から 3 日たっていない版を選ばない）。3 日を待たずに入れると決めたパッケージだけは、`--min-release-age-exclude=<パッケージ>` を付けて外す。共有ストアへ入れるときは読まない。

`<key>/bin` にラッパーができるのは、`dependencies` に書いたパッケージの bin だけ（`bins.js`。依存が持つ bin は出さない）。テストは `node --test bootstrap/npm/`。
