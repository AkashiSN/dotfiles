# Renovate チートシート

依存の版を上げる PR は GitHub App の Renovate が出す。設定は `.github/renovate.json` だけで、
実行は Renovate 側（このリポジトリに workflow は無い）。

## 何を追っているか

| 対象 | 拾い方 |
| --- | --- |
| `dot_config/aquaproj-aqua/aqua.yaml` の registry と packages | preset `github>aquaproj/aqua-renovate-config` |
| `.github/workflows/*` の action | `config:recommended`（github-actions manager） |
| Intel Mac のフォント（`run_onchange_before_10-install-packages.sh.tmpl` の `*_VERSION`） | `customManagers`。直前の行の `# renovate: datasource=... depName=...` コメントで取得元を決める |
| 共有ストアの npm の CLI（`bootstrap/npm/package.json` と `package-lock.json`。difit / cline / cf） | npm manager（`managerFilePatterns` で `bootstrap/npm/package.json` だけ）。lockfile も同じ PR で作り直す。版は完全一致のまま上げる（`packageRules` の `rangeStrategy: pin`） |
| 共有ストアの uv の CLI（`bootstrap/uv/<tool>/requirements.in` と、ハッシュ付きの `requirements.txt`。ansible / graphifyy） | pip-compile manager（`managerFilePatterns` で `bootstrap/uv/<tool>/requirements.txt`）。lockfile のヘッダのコマンド（`uv pip compile ...`）を uv で実行し直し、`requirements.in` の版も上げる。公開から 3 日経った版だけを選ぶ（`packageRules` の `minimumReleaseAge: 3 days`。ヘッダの `--exclude-newer=P3D` と揃える）。同じ `requirements.txt` を既定で拾う `pip_requirements` manager は無効にしてある。ヘッダのオプションは `--<名前>=<値>` の形で、Renovate が知っているものだけにする（`tests/renovate/regex.test.sh` が確かめる） |
| 共有ストアの Rust の toolchain（`bootstrap/25-shared-rust.sh` の `RUST_VERSION="<ver>"`） | `customManagers`（datasource `github-releases`、`depName` は `rust-lang/rust`）。Rust のリリースタグ（`1.99.1`）を追う |
| 共有ストアの agmsg（`bootstrap/22-shared-agmsg.sh` の `AGMSG_VERSION="<ver>"` と、直後の行の `AGMSG_COMMIT="<40桁>"`） | `customManagers`（datasource `github-tags`、`depName` は `fujibee/agmsg`、タグの `v` は `extractVersionTemplate` で外す）。2 行を 1 つの `matchStrings` で拾い、`AGMSG_COMMIT` は `currentDigest` として `autoReplaceStringTemplate` で版と一緒に書き換える。2 行の間に行を挟むと拾えない |
| Kiro CLI（`aqua.yaml` の `kiro.dev/kiro-cli@<ver>`、`registry: local`） | `customManagers` + `customDatasources.kiro`。aqua preset は `kiro.dev/...` を拾わないので専用に拾う。Kiro は GitHub Releases が無く、配布元の `manifest.json`（最新版だけを返す）を datasource にする。公開日時が無いので `minimumReleaseAgeBehaviour: timestamp-optional` |
| Codex（`aqua.yaml` の `openai/codex@rust-v<ver>`） | preset の専用 manager（タグの `rust-` を外して扱う）。同じ行を汎用 manager も `rust-v...` のまま拾い、タグ名が合わず誤った版を出すので、`packageRules` で `matchCurrentValue: /^rust-/` の汎用側を止める |
| 共有ストアの Terraform の版（`bootstrap/tenv-versions.txt`） | 追わない。プロジェクトの `required_version` と揃えて手で更新する |

agmsg の PR は、版と commit の両方が変わっているか確かめてからマージする（`bootstrap/22-shared-agmsg.sh` は、取得した tag の commit が `AGMSG_COMMIT` と違えば置かないので、片方だけ上がると共有側の更新が失敗する）。digest が更新されなかったときは、`curl -s https://api.github.com/repos/fujibee/agmsg/git/refs/tags/v<ver>` の `object.sha` を手で書く（注釈付きタグなら `git/tags/<sha>` の `object.sha`）。

npm と uv の lockfile は、推移的な依存も週 1 回（新しい PR と同じ月曜 0〜8 時台）の **lockFileMaintenance** の PR で新しい版へ上げる（`deps` とは別の PR）。ほかの PR は衝突したときだけ rebase するが、lockFileMaintenance の PR は main が進むたびに作り直す（`rebaseWhen: behind-base-branch`）。deps の PR がトップレベルの版を上げた後も、行が重ならなければ GitHub は衝突と出さないので、古いトップレベルを前提に解決した lockfile がそのまま残らないようにするため。推移的な依存にもリリースから 3 日待つ判定をかける。npm は `bootstrap/npm/.npmrc` の `min-release-age=3`、uv は `requirements.txt` のヘッダの `--exclude-newer=P3D` で行う（どちらも lockfile を作り直すときだけ効く。共有ストアは lockfile どおりに入れる）。`.npmrc` は lockfile と同じディレクトリに置く（Renovate は lockfile の隣の `.npmrc` だけを lockfile の生成に使う）。

npm / uv の CLI を足すときは、`bootstrap/npm/README.md` / `bootstrap/uv/README.md` の手順で lockfile を作り直してコミットする。

## PR のまとめ方

- **minor / patch は種別を問わず 1 本の PR（`groupName: deps`）にまとめる。** タイトルは
  `chore(deps): 依存を更新する`。major は従来どおり依存ごとに別の PR になる。
- まとめた PR の本文には `prBodyNotes` で「マージ後、どのマシンでも誰か 1 人が `chezmoi update` すれば
  共有ストアが揃い、他のユーザは次の起動から新しい版を使う」旨を足す（`docs/shared-store-cheatsheet.md`）。
- **Node.js（`nodejs/node`）だけは `deps` と別の PR（`groupName: nodejs`）にし、曜日・時間帯を問わず出す。**
  セキュリティ修正が minor / patch で出るので、週 1 回の窓を待たない。タイトルは
  `chore(deps): Node.js を v<版> に更新する`。`aqua.yaml` の Node の行は、ほかのパッケージの行と隣り合わせない
  （隣り合った行の変更は、別々の PR でも git が衝突として扱う）。
- monorepo 単位の既定グループ（`group:monorepos`）は外してある。グループは上の `deps` と `nodejs` だけ。
- **新しい PR を作るのは月曜 0〜8 時台（Asia/Tokyo）だけ。** 既に開いている PR の rebase や
  追加の更新の積み増しは毎回の実行で行う。
- aqua.yaml を変えた PR では `update-aqua-checksum.yaml` が `aqua-checksums.json` を作り直して
  同じブランチへ push する（まとめた PR でも同じ）。作るのは `aqua.yaml` の `checksum.supported_envs`
  （darwin / linux）の分だけ。Windows では aqua を使わないため、registry の Windows 版の定義が
  配布物と合わなくても（direnv v2.38 の `.exe` など）止まらない。
- チェックサムのコミットは CI 用の GitHub App のトークンで push する（Variable `CI_BOT_CLIENT_ID`、
  Secret `CI_BOT_APP_PRIVATE_KEY`。App の権限は Contents の read/write で、このリポジトリだけにインストール）。
  `GITHUB_TOKEN` で push すると、そのコミットに対する次の実行が「Approve workflow run」で止まるため。
  App の秘密鍵を作り直したら Secret も入れ替える。

## uv の lockfile の検査（`check-uv-lock.yaml`）

`bootstrap/uv/**` を変えた PR では、`bootstrap/uv/check_lock.py` が lockfile の版を制約にして `requirements.in` を解決し直し、パッケージの依存条件に合わない版や、足りない・余っている版があれば落とす。メタデータを読むだけで、インストールもビルドもしない。uv は `aqua.yaml` のピンを使う。

必要な理由: Renovate は lockfile の再生成に失敗しても（「Artifact update problem」のコメントが付く）、版とハッシュだけを書き換えた `requirements.txt` を PR に残す。共有ストアへの導入（`uv pip sync`）は条件を確かめないので、そのままマージすると合わない組み合わせが入る。2026-12-22 の PR #175 では、graphifyy 0.9.132 が公開から 3 日経っておらず再生成に失敗し、`tree-sitter` 0.27.0（条件は `<0.26`）などが残った。2026-12-28 の PR #181 でも、公開から約 2 時間半の graphifyy 0.9.136 を選んで同じ失敗をした。どちらも Renovate の版選びに待ち日数が無かったためで、pip-compile に `minimumReleaseAge: 3 days` を設定した。

あわせて `pip_requirements` manager を無効にした。既定で有効なこの manager も `requirements.txt` を拾い、公開からの日数を待たずに推移的な依存まで個別に上げようとしていた。PR #181 の本文には lockfile に入らない版（graphifyy 0.9.139、tree-sitter 0.27.0 など）が並び、推移的な依存の rapidfuzz だけを v4 に上げる PR #182 も出た。

落ちたら、Renovate のコメントで失敗の理由を見る。`--exclude-newer=P3D` が理由なら、`minimumReleaseAge` がヘッダの日数と揃っているか確かめ、PR 本文の rebase/retry にチェックを入れて作り直す。`aqua.yaml` の uv も上がる PR では、チェックサムのコミットが push されるまでの 1 回目の実行が落ちることがある（push 後の実行の結果を見る）。

## 版を止める・外す

`packageRules` に依存ごとの例外を書く。いまあるもの:

| 依存 | 扱い | 理由 |
| --- | --- | --- |
| `1password/cli` | 更新しない | GitHub リリースが無く版を解決できない |
| `simulot/immich-go` | `<1.0.0` | v 無しの古いタグ `1.21.3` を最新と誤認するため |

## 設定を変えたら

```sh
npx --yes --package renovate -- renovate-config-validator --strict .github/renovate.json
bash tests/renovate/regex.test.sh   # customManagers の正規表現と lockfile のヘッダを確かめる（bash tests/run.sh にも入っている）
```

`tests/renovate/regex.test.sh` は、`renovate.json` の `matchStrings` を Python の `re` に直して（JS 風の
`(?<name>` を `(?P<name>` へ）、RUST_VERSION / AGMSG_* / Kiro が期待どおりの
`depName` と `currentValue` で拾われることを確かめる。npm / pip-compile manager は、対象のファイルが共有ストアの lockfile だけであること、`pip_requirements` が無効であること、`requirements.txt` のヘッダが Renovate の読める形（`--<名前>=<値>`、許可されたオプション、`--python-version` が `dot_python-version` と同じ）であること、`--exclude-newer` の日数が `minimumReleaseAge` と同じであることを確かめる。manager や対象行の書き方を変えたら一緒に直す。

マージ後は Dependency Dashboard（issue）から実際にどう拾われたか確認できる。
