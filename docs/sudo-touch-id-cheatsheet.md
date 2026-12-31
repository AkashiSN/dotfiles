# sudo の Touch ID チートシート（macOS）

`sudo` のパスワードの代わりに Touch ID を使う。herdr / tmux のペインの中でも効く。
設定は `.chezmoiscripts/run_after_43-sudo-touch-id.sh.tmpl` が `chezmoi apply` で配置する。

## 使い方

```sh
sudo -k; sudo true   # 認証のキャッシュを消して試す。Touch ID のダイアログが出れば有効
```

| 場面 | 動作 |
| --- | --- |
| 手元の端末・herdr / tmux のペイン | Touch ID のダイアログが出る |
| ダイアログをキャンセルした・Touch ID を使えない | パスワードを聞く |
| SSH 越し（`SSH_CONNECTION` などがある） | パスワードを聞く |

## 仕組み

`/etc/pam.d/sudo` が最初に読む `/etc/pam.d/sudo_local`（macOS 14 以降。OS を更新しても残る）に 2 行置く。

```
auth       optional       /Library/PrivilegedHelperTools/pam_reattach.so ignore_ssh
auth       sufficient     pam_tid.so
```

- **`pam_tid.so`**: macOS 標準の Touch ID 認証。GUI（Aqua）セッションの中でしかダイアログを出せない。
- **`pam_reattach.so`**: `sudo` を GUI セッションへつなぎ直す。herdr のペインは `Background` セッションで動く
  （`launchctl managername` で分かる）ので必要。Apple Silicon は Homebrew、Intel は MacPorts の `pam-reattach` で入る。
- **コピーを使う理由**: `sudo` が root で読み込むモジュールなので、root しか書けない場所に置く。
  `/opt/homebrew` はグループ `brew` で書けるため、直接参照すると権限昇格に使える。`/usr/local/lib` も
  グループ書き込み可のことがあるので使わない。

## apply の動作

- 配置済みで中身も同じなら `sudo` を呼ばない。`pam-reattach` が更新されると、次の apply でコピーし直す。
- 配置した直後に `sudo` が動くか確かめ、動かなければ `sudo_local` を消してパスワード認証に戻す。
- 初回は、端末アプリ（Ghostty など）にコンピュータの管理を許可するか macOS が聞くことがある。`/etc/pam.d` への
  書き込みに対する確認（TCC の `SystemPolicySysAdminFiles`）なので、許可する。拒否すると配置に失敗し、パスワード認証のまま残る。
- 次のときは案内だけ出して見送り、次の apply で再試行する: `pam-reattach` が無い / 端末が無く `sudo` を使えない /
  `DOTFILES_SHARED_SKIP=1` / `sudo_local` に Touch ID 以外の設定がある（上書きしない。上の 2 行を手で足す）。
- `/etc/pam.d/sudo` が `sudo_local` を読まない macOS 13 以前では何もしない。

## やめるとき・困ったとき

**`sudo_local` を先に消す。** モジュールだけを消すと、`sudo` が PAM の初期化に失敗して使えなくなるおそれがある。

```sh
sudo rm /etc/pam.d/sudo_local
sudo rm /Library/PrivilegedHelperTools/pam_reattach.so
```

次の apply で再び配置されるので、やめたままにするなら `.chezmoiignore` に `.chezmoiscripts/43-sudo-touch-id.sh` を足す。

`sudo` が動かなくなったら、`sudo` を通らない管理者認証で消す。

```sh
osascript -e 'do shell script "rm /etc/pam.d/sudo_local" with administrator privileges'
```
