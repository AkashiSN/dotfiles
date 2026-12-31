# uv の CLI（共有ストアの uv）

root が `bootstrap/26-shared-uv.sh` で `$SHARED_ROOT/uv/<key>/tools/<tool>` に入れる Python 製の CLI。ツールごとに 1 ディレクトリで、次の 2 つを置く。

- `requirements.in`: トップレベルのパッケージを 1 行（extras 込み、版は `==` で固定）。用途の説明はここのコメントに書く
- `requirements.txt`: 推移的な依存までハッシュ付きで固定した lockfile。`requirements.in` から作る

どちらも Renovate が上げる（`docs/renovate-cheatsheet.md`）。`<key>/bin` にリンクができるのは、トップレベルのパッケージのコマンドだけ（`lib.py`）。

ツールを足す・版を手で変えるときは、ディレクトリ名をパッケージの正規化名（小文字、`.` `_` は `-`）にし、そのディレクトリで lockfile を作り直す。

```sh
uv pip compile --universal --generate-hashes --python-version=3.13 --exclude-newer=P3D --output-file=requirements.txt requirements.in
```

- `--python-version` は `dot_config/uv/dot_python-version` と揃える
- `--universal` は mac と Linux の両方で同じ lockfile を使うため（環境マーカー付きの依存も落とさない）
- `--exclude-newer` の日数は `.github/renovate.json` の pip-compile の `minimumReleaseAge` と揃える
- オプションは `--<名前>=<値>` の形にする（Renovate の pip-compile manager が空白区切りの値を読めない）

作り直したら、lockfile の版がパッケージの依存条件を満たすか確かめる（PR では `.github/workflows/check-uv-lock.yaml` が同じものを流す）。メタデータを読むだけで、何もインストールしない。

```sh
python3 -I bootstrap/uv/check_lock.py   # リポジトリの直下で
```

テストは `python3 -I -m unittest discover -s bootstrap/uv`。
