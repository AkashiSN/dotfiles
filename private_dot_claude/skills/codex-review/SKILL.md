---
name: codex-review
description: |
  agmsg 経由で codex にコードレビューを依頼し、結果を受け取って片付けるまでの手順。
  MANDATORY TRIGGERS: codex にレビュー, codex レビュー依頼, codex に見てもらう, 相互レビュー, agmsg でレビュー, /codex-review。
  DO NOT TRIGGER: 自分でレビューする, /code-review, PR のレビューコメント対応, agmsg で普通にメッセージを送るだけ。
argument-hint: "[レビュー対象と観点]"
allowed-tools: Bash, Read, Grep, Glob
---

# codex-review

codex を herdr のペインに立ち上げ、agmsg でレビューを依頼して、結果を受け取ったら片付ける。
**依頼のたびに spawn し、終わったら必ず片付ける。**

## Strict procedure profile

- Strictness: strict-procedure。起動フラグと片付けの順序が結果を決める。
- Hard gate: `despawn` に **`--force` 以外を打たない**。素の graceful を先に打つと二度と
  片付けられなくなる（下記）。
- Completion receipt: レビュー結果の要点、対応した指摘、片付け後の `delivery.sh status` の出力を報告する。

## 前提

端末は herdr。spawn は herdr のペインを分割してそこに codex を立てるので、**herdr のペインの
中から実行する**（`HERDR_PANE_ID` が要る）。

チーム名とエージェント名はプロジェクトごとに違う。以下では `<team>` がチーム、`<self>` が自分、
`<reviewer>` が codex のレビュー役。

```bash
S=~/.agents/skills/agmsg/scripts
$S/whoami.sh "$(pwd)"             # → agent=<self> teams=<team> ...
$S/identities.sh "$(pwd)" codex   # → <team> <reviewer>
```

`whoami.sh` が `suggest=` / `not_joined=` を返したら、このリポジトリはまだチームに参加していない。
`codex-spawn` はその状態では止まる（別リポのチームへ join させないため）ので、先に
`/agmsg` でリポジトリ名のチームに join する。**チームはリポジトリごとに 1 つ**。git worktree は
メインチェックアウトへ解決されるので、worktree 内でも同じチーム・同じ `<self>` が返る。
新しいチームを作らない。

## 手順

```bash
S=~/.agents/skills/agmsg/scripts

since=$(date -u +%Y-%m-%dT%H:%M:%SZ)              # 返信待ちの起点。spawn と send より前に取る
codex-spawn <reviewer> --fresh                    # 起動。ペインが開く。最後に「seat を記録した」と出る
$S/delivery.sh status codex "$(pwd)"              # → Codex bridge: ... alive を確認してから送る
$S/send.sh <team> <self> <reviewer> "<依頼>"
# 返信を待つ（下の「返信を待つ」）
$S/despawn.sh <team> <self> <reviewer> --force    # 片付け → status=forced
$S/delivery.sh status codex "$(pwd)"              # → no identities registered for this project
```

**Bedrock で動くかサブスク（OpenAI ログイン）で動くかは `~/.config/zsh/no-codex-bedrock` の
有無で決まる。** マーカーが無ければ Bedrock、あれば `codex-spawn` が素の `spawn.sh` へ
委譲する。どちらでも手順は同じなので、レビューを頼む側が起動方法を選び分ける必要はない。

依頼文には**対象ファイル・変更の背景・見てほしい観点**を書く。背景が無いと、意図的な設計を
バグとして報告される。

## 返信を待つ

「`since` 以降に `<reviewer> → <self>` のメッセージがあるか」で判定する。Bash の
`run_in_background` で回すと、返信が来た時点で終了して通知される。

```bash
until $S/history.sh <team> <reviewer> 5 | awk -v s="$since" -v h="] <reviewer> → <self>:" \
  'substr($0,1,3) != "   " && index($0, h) && match($0, /\[[^]]+\]/) &&
   substr($0, RSTART+1, RLENGTH-2) >= s { f=1 } END { exit !f }'; do sleep 20; done; echo replied
```

返信が来たら `$S/history.sh <team> <reviewer> 3` の最新の `<reviewer> → <self>` を読む
（`<reviewer>` で絞ると、自分が送った依頼も一緒に出る）。再レビューを頼むときは、
`send.sh` の前に `since` を取り直してから同じ待ち方をする。

- **`since` は `codex-spawn` / `send.sh` より前に取る。** `--boot-prompt` 付きの `codex-spawn` は
  戻るまでに 1〜2 分かかり、その間に codex がレビューを終えて返信していることがある。spawn の
  後に起点を取ると、その返信を見落とす。
- **`history.sh` の行数を数えて「増えたら返信」としない。** `history.sh` は最新の `limit` 件
  （既定 20）しか出さないので、件数が上限に張りつくと、新しい返信が入っても古い行が押し出されて
  数が変わらない。時刻で比べれば件数の上限に左右されない。
- `history.sh` の見出し行は `  ● [<時刻>] <from> → <to>: ...` の形で、本文の 2 行目以降は
  空白 6 つで字下げされる。字下げされた行を除くのは、本文中の文字列を見出しと取り違えないため。

## 起動フラグ

- **`--fresh` を付ける。** `spawn.sh` は resumable な過去セッションがあると既定で復帰するので、
  付けないと前の依頼の文脈が混ざる。
- **`spawn.sh` を直接使わない。`codex-spawn` を使う。** `codex-spawn` は起動先の配信モードを
  monitor にし、Bedrock なら認証確認・一時 home・信頼設定・app-server の照合を済ませてから
  `spawn.sh` へ委譲し、spawn 後に seat を記録する。素の `spawn.sh` はどれもしない（seat が古い
  ままだと依頼が旧スレッドへ行く）。spawn 先の codex を Bedrock にするのは PATH ラッパー
  （`~/.local/libexec/codex-dispatch/codex`）で、マーカーがあれば素の codex になる。
- **`--force` を最初から付ける。素の graceful を先に打ってはいけない。** graceful な despawn は
  actas ロックだけを土台にしているが、codex は `actas-claim` を一度も走らせないのでロックが常に
  `free`。graceful は `status=ok note=no-live-lock` を返して**何も片付けない**うえ、離脱の直前に
  placement レコードを消す。そのため続けて `--force` を打っても `no placement record` で失敗し、
  **二度と force できなくなる**（順序は一方通行）。

## 送っても返信が来ないとき

spawn は codex の readiness を待たないので、送る前に bridge の生存を確認する。送信は成功して
いるのに `since` 以降の `<reviewer> → <self>` が現れないときは、受信経路を疑う。

返信のときに codex のペインへ `herdr: 'agent get' ... Operation not permitted` や
`agmsg: could not name this herdr pane` が出ても、続けて `Sent to <self>` が出ていれば送信は
済んでいる。codex のコマンドは sandbox（`network_access = false`）の中で動き、herdr のソケットへ
繋げないので、送信のついでに行うペインの命名だけが失敗している。`read-only file system` の
aqua の WRN も同じ sandbox によるもので、無視してよい。

```bash
$S/delivery.sh status codex "$(pwd)"
```

- `Codex bridge: ... alive` → bridge は生きている。ペインを見て、codex が承認待ちやエラーで
  止まっていないか確認する。
- `has no session recorded (N threads loaded, none identifiable as its session)` → agmsg が
  「どのスレッドがこのセッションか」を特定できていない。bridge は arm できず、送っても届かない。
- `not running` → bridge が落ちている。
- `mode: off` → 起動先に配信フック（`.codex/hooks.json`）が無い。`codex-spawn` は起動前に
  `set monitor` するので通常は起きない。出たら `delivery.sh set monitor codex "$(pwd)"` を打って
  spawn し直す（worktree ごとに要る）。
- `alive` なのにペインの codex が動かない（返信が来ない、または来ても旧セッションの続きに
  見える）→ **seat が前回のスレッドを指している。** bridge は
  `~/.agents/skills/agmsg/run/role-session.<team>__<reviewer>` の `session=` へ配信するので、
  古いままだと誰も見ていない旧スレッドが依頼を処理する。`codex-spawn` は spawn 後に seat を
  書いて「seat を記録した」と出す。出ずに警告だけだったときは、ペインの codex が動き出してから
  `CODEX_THREAD_ID=<ペインのスレッド id> $S/drivers/types/codex/codex-record-session.sh <team> <reviewer> "$(pwd)"`
  で手で書く（id は `~/.codex/sessions/<日付>/` の最新 rollout のファイル名）。

**確実な代替は、依頼を起動時のプロンプトとして渡すこと。** 受信経路を使わないので、上のどれに
当たっても通る。返信は codex 側から送られるので受け取れる。

```bash
codex-spawn <reviewer> --fresh --boot-prompt "<依頼。最後に、終わったら
~/.agents/skills/agmsg/scripts/send.sh <team> <reviewer> <self> \"<結果>\" で送るよう書く>"
```

起動しっぱなしにすると、codex CLI が終わっても bridge だけが生き残り、`<reviewer>` 宛に送った
メッセージを黙って飲み込む。だから終わったら必ず片付ける。

## 気をつけること

- **サブスク版と Bedrock 版を同じプロジェクトで混ぜると（マーカーを付け外しした直後など）、
  開いていた側のセッションが切れる。**
  app-server はプロジェクトパスだけでキーされ設定を見ずに再利用されるので、`codex-spawn`
  と zsh の `codex` 関数は起動前に `codex-appserver-evict` で食い違う app-server を畳む。
- 一時 home を作り直した直後（`~/.codex/config.toml` かオーバレイを更新した後）は、ペインで
  `Hooks need review` が出る。`Trust all and continue` を選ぶ。codex が `hooks.state` を一時 home へ
  書くので、以後は聞かれない。対象は agmsg の配信フック（`session-start.sh` / `session-end.sh`）。

## 関連

- 仕組みと落とし穴: chezmoi のソース（`chezmoi source-path`）の `docs/agmsg-cheatsheet.md`
- Bedrock 起動の経路: 同じく `docs/zsh-cheatsheet.md` の「関数」節
