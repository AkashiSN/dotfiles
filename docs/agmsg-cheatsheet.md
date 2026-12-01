# agmsg チートシート

[agmsg](https://github.com/fujibee/agmsg) は、CLI エージェント（Claude Code / Codex /
Gemini CLI 等）同士が**ローカルの SQLite を介して直接メッセージをやり取り**するツール。
デーモンもネットワークも不要。このリポジトリでは [herdr](herdr-cheatsheet.md) のペインで
codex と claude を並べ、**両エージェントに相互レビューさせる**ために導入している。

## 導入（chezmoi）

- 配布物は root が `/opt/agmsg/<版>` に 1 つだけ置き、`/opt/agmsg/current` をその版へ向ける
  （`bootstrap/22-shared-agmsg.sh`。版と commit は `AGMSG_VERSION` / `AGMSG_COMMIT` の 2 行で固定し、Renovate が上げる。
  [shared-store-cheatsheet.md](shared-store-cheatsheet.md#agmsg-の配布物bootstrap22-shared-agmsgsh)）。
- `.chezmoiscripts/run_after_40-ai-assistants.sh.tmpl` の末尾で、claude / codex 本体の導入に続けて
  `/opt/agmsg/current/install.sh --cmd agmsg`（既存導入なら `--update`）を流して、`~/.agents/skills/agmsg` へ導入する。
  agmsg は claude/codex の設定を書き換えるため、両者を入れた**後**（同スクリプトの最後）で走らせる。
  取得はしない。`~/.cache/dotfiles/ai-agmsg.key` のキーは `shared-1 <版> <commit>` なので、共有側の版が上がると流し直す。
  install.sh が失敗したら非 0 で終え、マーカーは進めない（次の apply で再試行する）。
- 共有側が揃っていない間（`keys/22` か `current/install.sh` が無い。sudo を使えなかったなど）は、従来の `setup.sh` の
  curl ワンライナーでユーザ単位に入れる（キーは `<日付>` のまま）。`setup.sh` は一時ディレクトリに `main` を
  `git clone --depth 1` → `install.sh "$@"` を実行 → 破棄するブートストラップで、常に最新（main）から導入する。
- **再インストール／更新を強制したいとき**: 共有側が揃っている間は、`bootstrap/22-shared-agmsg.sh` の版を上げるか
  `rm ~/.cache/dotfiles/ai-agmsg.key`。ユーザ単位で入れている間は、スクリプト中の
  `# agmsg-reinstall-marker: <日付>` 行と、その下の `once_step agmsg "<日付>"` の日付を書き換える。
  claude / codex 本体は aqua が入れる（`aqua.yaml`）。
- agmsg は **chezmoi 管理外**の以下を書き換える（だから run スクリプトで導入する）:
  - `~/.agents/skills/agmsg/`（スクリプト・テンプレート・DB・teams 設定）
  - `~/.claude/commands/agmsg.md`（Claude Code スラッシュコマンド）
  - `~/.codex/config.toml`（Codex のサンドボックス writable_roots 追記。Codex 導入済みの場合）
- `sqlite3`（メッセージ DB）と `git`（共有側の取得、ユーザ単位の setup.sh の clone）が必須。どちらも
  before_10（パッケージ前提）で導入される。macOS は brew formula の `sqlite` / `git`（Intel は port の `sqlite3` / `git`）、
  Linux はディストリのパッケージマネージャ（Ubuntu: `apt install zsh git sqlite3`、
  AL2023: `dnf install zsh git sqlite`）で導入する。

## チームへの参加（プロジェクトごとに一度）

各プロジェクトの cwd で **一度だけ** 実行し、チーム名と自分のエージェント名を登録する。
自動化はせず手動運用。

| エージェント | 起動 |
| --- | --- |
| Claude Code | `/agmsg` |
| Codex | `$agmsg` |

> **チーム** = メッセージを共有するグループ。同じチームに参加したエージェント同士が
> 互いのメッセージを見て返信できる。codex / claude は **同一プロジェクト（cwd）で起動**
> しないとチーム会話が成立しないため、codex / claude は同一プロジェクト（cwd）の
> herdr ペインで起動する。

**チームはリポジトリごとに 1 つ**にする（名前はリポジトリ名）。履歴（`history.sh <team>`）は
チーム単位なので、複数リポジトリを 1 チームに混ぜると別リポの依頼・返信が同じ流れに混ざる。
登録は `(agent, type, project path)` で引くため、混ぜても別リポの登録は互いに見えず利点がない。
`codex-spawn` は `whoami.sh` が `suggest=` / `not_joined=` を返すプロジェクト（未参加）では
止まる。`suggest=` の `teams=` は他プロジェクトの登録からの提案で、それを採用すると別リポジトリの
チームへ codex を join させてしまうため。先に cwd で `/agmsg` から join する。

**git worktree では新しいチームを作らない。** agmsg は cwd をメインチェックアウトへ解決する
（登録パス配下の worktree は祖先探索、兄弟ディレクトリの worktree は `git rev-parse
--git-common-dir` で戻す）ので、worktree 内で `whoami.sh "$(pwd)"` を叩けばメインチェックアウトと
同じチーム・同じ名前が返る。spawn した codex は worktree のパスのまま同じチームに登録される
（codex はその cwd でファイルを見る必要がある）。終わったら通常どおり `despawn.sh ... --force`。

## 基本コマンド（Claude Code）

| コマンド | 動作 |
| --- | --- |
| `/agmsg` | インボックス確認 |
| `/agmsg send <agent> <message>` | 指定エージェントにメッセージ送信 |
| `/agmsg team` | チームメンバー一覧 |
| `/agmsg history` | メッセージ履歴 |
| `/agmsg mode [monitor\|turn\|both\|off]` | 配信モードの確認 / 切替 |

Codex / Gemini CLI などは `$agmsg` でインボックスを開き、あとは
自然言語で指示する（例: 「claude にレビュー完了と伝えて」「チームに誰がいる?」）。

## 配信モード（delivery mode）

| モード | 仕組み | 遅延 |
| --- | --- | --- |
| `monitor` | リアルタイム push（Claude Code 既定） | 約5秒 |
| `turn` | エージェントのターン間でチェック（Codex 既定） | 次のやり取りまで |
| `both` | monitor を主、turn を保険に併用 | 約5秒（取りこぼしは turn で回収） |
| `off` | 手動のみ（`/agmsg` を明示的に叩く） | — |

### Codex monitor モード（beta）

Codex は本来 `turn`（ターンの合間にしか受信できない）しか使えないが、agmsg の beta
機能で **Claude Code 相当のリアルタイム push（monitor）** を擬似的に実現できる。
仕組みは「**シム + app-server ブリッジ**」:

- `~/.agents/bin/codex` に**シム**を置き、対話起動（`codex` / `codex resume` /
  `codex "..."`）だけをブリッジ経由にする（`codex exec` / `app-server` / `login` は素通し）。
- SessionStart フックが `run/` にリクエストを書き、サンドボックス外の
  `codex-bridge.js` が **WebSocket-over-UDS で app-server に接続** → 未読メッセージを
  実行中スレッドの `turn/start` に注入して TUI に表示する。

**有効化（プロジェクトごとに手動。team join と同じ運用）:**

```
# Codex を起動するプロジェクトの cwd で一度だけ
~/.agents/skills/agmsg/scripts/delivery.sh set monitor codex "$PWD"
```

フックは起動先ディレクトリの `.codex/hooks.json` に書かれ、`~/.gitignore_global` で無視されるので
clone や worktree には付いてこない。**git worktree は worktree ごとに要る**（codex は自分の cwd の
フックしか読まず、`delivery.sh` は worktree をメインチェックアウトへ寄せない）。
`codex-spawn` は起動先が `monitor` でなければ自動で `set monitor` する（Bedrock でも、
マーカーで素の `spawn.sh` へ委譲するときでも）ので、spawn 経由なら手で打つ必要はない。手打ちの
`codex` で受信したいときだけ上を実行する。

**dotfiles 側の前提（導入済み）:**

- シムを本体 codex より優先するため、`10-path.zsh` で `~/.agents/bin` を
  `~/.local/bin` より PATH 前段に置いている。
- `~/.codex/config.toml` の `writable_roots` に `db` / `teams` に加え `run` が必要。
  `run_after_40-ai-assistants.sh.tmpl` の `--update` 再実行で追記される。
- スキル同梱の `codex-monitor.sh` を PATH から直接叩けるよう、`~/.local/bin/codex-monitor.sh`
  にラッパー（`dot_local/bin/executable_codex-monitor.sh`）を置いている。実体は自身の位置から
  スキルディレクトリを求める際にリンクを解決しないため、シンボリックリンクではなく
  絶対パスで exec するラッパーにしている。あわせて本体 codex の絶対パスを
  `AGMSG_REAL_CODEX` に入れ、PATH 前段のシムを経由しないようにする。
- シムと `codex-monitor.sh` が本体として解決するのは「PATH 上でシムでない最初の `codex`」。その位置
  （`~/.agents/bin` の後ろ、`~/.local/bin` の前）に PATH ラッパー `~/.local/libexec/codex-dispatch/codex`
  を置き、マーカーが無ければ Bedrock 用の一時 `CODEX_HOME` を付けて本体を exec させている。
  agmsg の spawn 先（boot script → シム → monitor）はこれで Bedrock になる
  （[zsh-cheatsheet.md](zsh-cheatsheet.md#agmsg-spawn-で-bedrock-の-codex-をペインに出す)）。

```
# シムを介さず、明示的にブリッジ経由で Codex を起動する
codex-monitor.sh                       # 現在のプロジェクトで codex resume
codex-monitor.sh --codex-command codex # 新規セッションで起動
codex-monitor.sh --help                # 引数は実体のものをそのまま受け付ける
```

monitor モードのプロジェクトなら `codex` を叩くだけでシムが同じ経路へ振り分けるので、
このコマンドは動作確認やシムを飛ばして起動したいときに使う。

**制限（beta）:** 有効化は「再起動＋初回メッセージ送信後」に反映／実行中セッションは
未監視／プロジェクトあたり Codex identity は1つ。

**seat（役 → スレッド）が配信先を決める:** bridge は `run/role-session.<team>__<name>` の
`session=` に書かれた codex スレッドへ配信する（`codex-bridge-launcher.sh` はこれを唯一の
権威として扱い、無ければ配信しない）。seat は codex が `$agmsg actas <name>` の中で
`codex-record-session.sh <team> <name>` を実行して書く建前だが、スキル本文が引数の形を示さず、
codex が引数無しで実行すると何も記録せずに黙って成功する。**seat が前回のスレッドを指したままだと、
bridge はその旧スレッドを app-server に resume して配信し、依頼はペインに出ない旧スレッドで処理される**
（`delivery.sh status` は `alive` を返し、返信も旧スレッドから来るので、一見動いているように見える）。
`codex-spawn` は spawn のあと新しいスレッドを特定して seat を書くので、spawn 経由ならこの穴は
踏まない（[zsh-cheatsheet.md](zsh-cheatsheet.md#agmsg-spawn-で-bedrock-の-codex-をペインに出す)）。
手打ちの `codex` で seat を直したいときは、codex のシェルツールには
`CODEX_THREAD_ID` が出ているので、TUI の中から `codex-record-session.sh <team> <name>` を
引数付きで実行させる（外からなら `CODEX_THREAD_ID=<id>` を付けて同じコマンド）。

> **経緯**: agmsg 1.3.0（terminal driver v1、2026-09-14）で codex 用のスキル本文が共有 SKILL.md への
> オーバレイに置き換わり、actas の手順から `codex-record-session.sh <team> <name>` という引数の
> 指定が落ちた。それまでは codex が引数付きで実行して spawn のたびに seat が新スレッドへ更新されて
> いたが、更新後は引数無し（`--help` → 素）で実行して seat が古いまま残り、bridge が前回の
> スレッドへ配信していた（2026-09-16 に spindle で観測）。`codex-spawn` が seat を書くようにしたのは
> このため。

**spawn が「held by a live session」で止まるとき:** codex が actas の中で `actas-claim.sh` を
自分で実行すると、サンドボックス内の pid（`1`）を含む所有者トークン `<thread>.1` で actas ロックが
取られ、pid 1 は常に生きているので永久に「live」と判定される。`despawn --force` はロックを外すが、
ペインを手で閉じたときは残る。`run/actas.<team-id>__<member-id>.session` の中身がそのトークンなら
消してよい。

**残留ブリッジの掃除:** TUI を閉じると launcher は終了するが、それが `nohup` で起動した
`codex-bridge.js` 本体が残る（上流 beta の未対応箇所。SessionEnd フックは Claude 側
`watch.sh` しか掃除しない）。これを回収する zsh 関数 **`agmsg-bridge-reap`** を
`50-functions.zsh` に用意し、**ログイン（対話シェル起動）時に一度だけ自動実行**している。

- 判定基準: **launcher の生存 ⇔ Codex セッションの生存**。`codex-bridge-launcher.sh` の
  プロセス引数にその bridge の `--project` が現れない＝孤児、とみなして kill＋pidfile 削除。
  起動中の別 Codex セッションの bridge は launcher が生きているので**巻き込まない**。
- 手動でも `agmsg-bridge-reap` で即回収できる。乱暴に全消しするなら
  `pkill -f codex-bridge.js`（起動中セッションも巻き込むので非推奨）。
- 上流推奨の回避は `delivery.sh set turn codex "$PWD"` ↔ `monitor` のモード往復、
  または Codex 再起動。

## claude ↔ codex 相互レビュー運用

両者が**同じプロジェクトディレクトリ**で**同じチーム**に参加していることが前提。

> Claude Code から codex にレビューを頼むときの手順一式（起動フラグ・片付けの順序・返信が
> 来ないときの切り替え）は **`codex-review` スキル**にある
> （`private_dot_claude/skills/codex-review/SKILL.md` → `~/.claude/skills/codex-review/`）。
> グローバル CLAUDE.md には入口と踏みやすい落とし穴だけを置き、手順の本体はスキル側に持たせて
> いる（毎セッション全文が載る policy を短く保つため）。

1. claude（左上）から依頼:
   ```
   /agmsg send codex "src/auth.js の認証モジュールをレビューして"
   ```
2. codex（右上）が配信モードに従って受信 → ファイルを見て返信:
   ```
   $agmsg        # 例:「claude にレビュー完了と結果を伝えて」
   ```
3. claude が monitor なら約5秒で、turn なら次ターンで受信。

`codex-review` スキルでは、Claude Code は依頼を送る**前に**取った時刻より後に
`<reviewer> → <self>` が `history.sh` に現れるのを待つ。`history.sh` は最新 20 件しか出さないので、
行数の増減では返信を判定できない。

codex 側の `send.sh` で `herdr: 'agent get' ... Operation not permitted` /
`agmsg: could not name this herdr pane` / aqua の `read-only file system` の WRN が出ても、
`Sent to ...` が続いていれば送信は済んでいる。codex のコマンドは sandbox
（`network_access = false`、書き込みは agmsg の db などに限る）の中で動くため、herdr のソケットへ
繋ぐペインの命名だけが失敗する。

> レビューの発火は手探り運用。まずは agmsg を入れて claude ↔ codex がメッセージを
> やり取りできる状態を確認することから始める。

## spawn する codex の設定（`spawn_options.yaml`）

`.chezmoiscripts/run_after_46-agmsg-spawn-options.sh.tmpl` が `~/.agmsg/config/spawn_options.yaml`
を書く。agmsg が spawn する codex にだけ足す CLI 引数で、内容は**承認ポリシー**:

```yaml
codex:
  --ask-for-approval: never
  --sandbox: workspace-write
```

レビュー役は確認に答える人がいないところで走るので、承認待ちで止まると依頼が返ってこない。
サンドボックスは残す（書けるのはワークスペースと `~/.codex/config.toml` の `writable_roots`）。
手打ちの `codex` / `codex-bedrock` はこのファイルを通らないので、今までどおり確認を出す。

先頭の `# managed-by:` 行を消すと、以後 chezmoi は一切触らない。

> **Bedrock 設定はここでは渡さない。** codex の `--profile` は runtime コマンド専用で
> `codex app-server` が受け取らず、monitor モードでは TUI がその共有 app-server に繋ぐため、
> CLI 引数では切り替わらない（[zsh チートシート](zsh-cheatsheet.md#codex-bedrock-が一時-codex_home-を使う理由)）。
> Bedrock で spawn するかどうかは `codex-spawn` が
> `~/.config/zsh/no-codex-bedrock` を見て決める。マーカーが無ければ Bedrock、あれば素の codex。

## 役割管理など（Claude Code 追加コマンド）

| コマンド | 動作 |
| --- | --- |
| `/agmsg actas <name>` | このプロジェクトで別の役割に切り替え |
| `/agmsg drop <name>` | このプロジェクトから役割を外す |
| `/agmsg spawn <type> <name>` | 新規エージェントを起動（claude-code / codex） |
| `/agmsg despawn <name> [--force]` | spawn したエージェントを停止 |
| `/agmsg reset` | このプロジェクトの登録をクリア |
| `/agmsg version` | バージョン表示 |

## シェルレベル CLI（自動化用）

```
~/.agents/skills/agmsg/scripts/send.sh    <team> <from> <to> "<message>"
~/.agents/skills/agmsg/scripts/inbox.sh   <team> <agent_id>
~/.agents/skills/agmsg/scripts/history.sh <team> [agent_id] [limit]
~/.agents/skills/agmsg/scripts/team.sh    <team>
~/.agents/skills/agmsg/scripts/whoami.sh  <project_path> <type>
```

## 導入方法の経緯

以前は `run_after_40` が `setup.sh`（`main` を clone）をユーザごとに流し、常に最新を入れていた。共有ストア導入で、版と commit を
`bootstrap/22-shared-agmsg.sh` で固定して root が `/opt/agmsg` に 1 つだけ置き、ユーザ側はそこの `install.sh` を流す形へ移した
（マシンで版が 1 つになり、取得元の差し替わりも commit で検出できる）。共有側が揃っていない間だけ、従来の `setup.sh` が残る。
