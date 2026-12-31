"""プロジェクトの画面とローカルの HTTP サーバー.

1 つのサーバーで複数のプロジェクトを扱う。プロジェクトの画面・API・音声はすべて /p/<id>/ の下に置く（id は登録簿の
短い id）。タブは元の曲（キー ""、/p/<id>/o/）と書き出した曲（キーはファイルの stem、/p/<id>/v/<stem>/）。
画面で変えたもの（削除の編集・書き出した曲・マーカーの状態・表示の状態・最後に開いたタブ）は、そのたびにプロジェクトへ保存する。
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import io
import json
import os
import re
import signal
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TextIO
from urllib.parse import quote, unquote

from . import analysis, draft
from .analysis import _peaks_of
from .cutter import JOIN_METHOD, Cutter, _parse_ranges, cut_data, default_name, flac_to_wav, save_cut
from .markers import (INTERVALS, MarkerState, apply_resolve, export, fps_of, load_state, merged, save_state,
                      state_hash, to_frames)
from .jobs import JobQueue, reap_leftovers
from .picker import KINDS, NoPicker, PickerBusy, default_picker
from .project import Project, ProjectError, enclosing_project, file_sha1, resolve_input, write_json_atomic
from .registry import Registry

# 画面の HTML（CSS と JavaScript も含む）。chezmoi で ~/.local/libexec/beatcut/page.html に置く。
# __TITLE__ と __DATA__ をタブの名前と埋め込むデータに置き換えて使う
PAGE = Path(__file__).resolve().parent.parent / "page.html"
# 開始画面（最近のプロジェクトの一覧）。データは /api/recent から読む
START = Path(__file__).resolve().parent.parent / "start.html"
# タブのアイコン（アプリのアイコンと同じ波形）。どの画面も /favicon.svg を指す
FAVICON = Path(__file__).resolve().parent.parent / "favicon.svg"
# カット画面（骨組みは join.html）と、画面で共有する JavaScript（common.js。自動保存・エラー表示・波形）
JOIN = Path(__file__).resolve().parent.parent / "join.html"
COMMON = Path(__file__).resolve().parent.parent / "common.js"
JOIN_TAB = "__join__"  # project.json の last_tab に入れる、カット画面の印（タブのキーとは重ならない）
AUDIO_TYPES = {"flac": "audio/flac", "wav": "audio/wav", "mp3": "audio/mpeg"}
API_VERSION = 1  # アプリ（app/main.swift の probe）も同じ値を見る

# 解析が済んでいないプロジェクトの画面。__TITLE__ と __DATA__（{"id", "name", "analysis"}）を置き換えて使う。
# 解析を待っている・解析中なら /api/status を 2 秒ごとに見て、終わったら開き直す
STATUS_PAGE = """<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<title>__TITLE__ の解析</title>
<style>
:root{--bg:#fbfaf7;--fg:#1d1d1f;--mut:#6e6e73;--line:#e3e1dc;--acc:#c2410c;--card:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#ededed;--mut:#9a9a9a;--line:#2c2c2c;--acc:#fb923c;--card:#1f1f1f}}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.6 -apple-system,"Hiragino Sans",sans-serif}
main{max-width:760px;margin:0 auto;padding:28px 24px 60px}h1{font-size:20px;margin:14px 0 8px}a{color:var(--acc)}
pre{white-space:pre-wrap;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px;font-size:12px}
button{font:inherit;padding:4px 12px;border-radius:6px;border:1px solid var(--acc);background:var(--acc);color:#fff;cursor:pointer}
button:disabled{opacity:.5;cursor:default}.mut{color:var(--mut)}
</style>
<main>
<a href="/">← プロジェクト一覧へ</a>
<h1 id="name"></h1>
<p id="msg"></p>
<pre id="err" hidden></pre>
<p><button id="go" hidden></button> <span class="mut" id="note"></span></p>
</main>
<script>
const D=__DATA__;
const STAGES={stems:'楽器の分離',vocals:'歌の分離',features:'特徴量',structure:'構成の解析',hits:'音ハメの候補',view:'画面用のデータ'};
const $=id=>document.getElementById(id);
$('name').textContent=D.name;
function show(a){
  const wait='終わるとこの画面を開き直します。';
  const msg={queued:'解析の順番を待っています。'+wait,
    running:(a.stage?'解析しています（'+(STAGES[a.stage]||a.stage)+'）。':'解析を始めています。')+wait,
    failed:'解析に失敗しました。もう一度解析すると、できあがった分離音はそのまま使い、特徴量と画面用のデータは作り直します。',
    missing:'解析されていません。',
    frozen_error:'解析の成果物に不備があります。この画面からは作り直しません（作り直すと拍やつなぎ目が変わるため）。下の直し方に従ってください。'};
  $('msg').textContent=msg[a.status]||a.status;
  $('err').hidden=!a.error;$('err').textContent=a.error||'';
  const retry={failed:'もう一度解析する',missing:'解析する'}[a.status];
  $('go').hidden=!retry;$('go').textContent=retry||'';
}
$('go').onclick=async()=>{
  $('go').disabled=true;
  try{const r=await fetch('/api/analyze',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:D.id})}).then(x=>x.json());
    if(r.error){$('note').textContent=r.error;$('go').disabled=false}else location.reload()}
  catch(e){$('note').textContent='サーバーに繋がりません（beatcut は動いていますか）';$('go').disabled=false}
};
show(D.analysis);
if(D.analysis.status==='queued'||D.analysis.status==='running'){
  setInterval(async()=>{
    try{const st=await fetch('/api/status').then(x=>x.json());
      const j=(st.jobs||[]).find(j=>j.id===D.id&&j.kind==='analyze');
      if(!j||j.status==='done'||j.status==='failed'){location.reload();return}
      $('note').textContent='';show({status:j.status,stage:j.stage,error:null})}
    catch(e){$('note').textContent='サーバーに繋がりません（beatcut は動いていますか）'}
  },2000);
}
</script>
"""


def tab_url(base: str, key: str) -> str:
    """プロジェクトの下（base は /p/<id>/）のタブの URL。JOIN_TAB ならカット画面."""
    if key == JOIN_TAB:
        return base + "join/"
    return base + ("o/" if not key else f"v/{quote(key)}/")


def _fill(template: str, title: str, data: dict) -> str:
    """< は \\u003c にして埋め込む（名前の </script> や <!-- が script の要素を壊さない）."""
    return template.replace("__TITLE__", html.escape(title)).replace(
        "__DATA__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"))


def _render(payload: dict, template: Path = PAGE) -> str:
    return _fill(template.read_text(encoding="utf-8"), payload["name"], payload)


def _gone_page(msg: str) -> str:
    return ('<!doctype html><html lang="ja"><meta charset="utf-8">'
            '<link rel="icon" href="/favicon.svg" type="image/svg+xml"><title>プロジェクトが見つかりません</title>'
            f'<main style="font:14px/1.6 sans-serif;max-width:760px;margin:28px auto;padding:0 24px">'
            f'<p>{html.escape(msg)}</p><p>一覧から外すか、プロジェクトを開き直してください。</p>'
            '<p><a href="/">← プロジェクト一覧へ</a></p></main>')


def _settings(body: dict) -> dict:
    """画面の削除の編集（edit と書き出した曲の設定に共通の形）を検めて正規化する."""
    remove, mute = body.get("remove", []), body.get("mute", [])
    if not isinstance(remove, list) or not isinstance(mute, list):
        raise ValueError("remove / mute は文字列の並びで送ってください")
    return dict(remove=[str(r) for r in remove if r], mute=[str(m) for m in mute if m],
                search=bool(body.get("search", True)), trim=bool(body.get("trim", True)),
                xfade_ms=float(body.get("xfade_ms", 20.0)))


def _number(body: dict, name: str) -> float:
    v = body.get(name)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{name} は数で指定してください")
    return float(v)


def _state(body) -> MarkerState:
    """画面から受けたマーカーの状態。applied は受け取らない（サーバーだけが書く）."""
    if not isinstance(body, dict):
        raise ValueError("マーカーの状態の形が違います")
    st = MarkerState.from_dict({k: v for k, v in body.items() if k != "applied"})
    if st.interval not in INTERVALS or st.align not in ("attack", "beat"):
        raise ValueError(f"マーカーの状態の値が違います（interval={st.interval}, align={st.align}）")
    st.lead = float(st.lead)
    return st


class App:
    """サーバーが持つもの: プロジェクト、タブごとの解析と画面の波形、つなぎ直し用の Cutter."""

    def __init__(self, project: Project, resolve=None, base: str = "/", jobs_of=None):
        self.project = project
        self.jobs_of = jobs_of or (lambda: None)  # 待ち行列（JobQueue）を返す。None なら追加の分離はできない
        self.resolve = resolve  # None なら打つときに起動中の Resolve へ繋ぐ
        self.base = base  # このプロジェクトの URL の頭（/p/<id>/）
        self._data: dict[str, dict] = {}
        self._views: dict[str, dict] = {}
        self._cutter: Cutter | None = None
        self.lock = threading.Lock()  # 解析の読み込みとキャッシュ
        self.cut_lock = threading.Lock()  # つなぎ直しと書き出しの番号
        self.mlock = threading.RLock()  # マーカーの状態の読み直し〜保存（applied を取りこぼさない）
        self._seq_locks: dict[str, threading.Lock] = {}  # 宛先ごとの、自動保存の順番の確かめと書き込み
        self._seqs: dict[str, dict[str, int]] = {}  # 宛先ごとの、画面ごとの最後に書いた番号

    # タブ ----------------------------------------------------------------------------
    # プロジェクトの状態は、ほかのスレッドやハンドル（CLI など）も書くので、いつも snapshot で読む
    def has(self, key: str) -> bool:
        return not key or key in self.project.snapshot().get("cuts", {})

    def opens(self, key: str) -> bool:
        """タブを開けるか（カット画面はいつでも。書き出した曲は、記録があってファイルも残っているとき）."""
        return key == JOIN_TAB or self.has(key) and self.file(key).is_file()

    def file(self, key: str) -> Path:
        return self.project.song if not key else self.project.root / self.project.snapshot()["cuts"][key]["file"]

    def data(self, key: str) -> dict:
        with self.lock:
            if key not in self._data:
                self._data[key] = analysis.load(self.project) if not key else cut_data(self.project, key)
            return self._data[key]

    def view(self, key: str) -> dict:
        """タブの音の波形とスペクトログラム。元の曲は凍結した view.json、書き出した曲はその音から作る."""
        with self.lock:
            if key not in self._views:
                self._views[key] = analysis.load_view(self.project) if not key else analysis.view_of(self.file(key))
            return self._views[key]

    def cutter(self) -> Cutter:
        if self._cutter is None:
            self._cutter = Cutter(self.project)
        return self._cutter

    def marker_state(self, key: str) -> MarkerState:
        """タブのマーカーの状態。初めて開いた書き出した曲では最初の状態を書くので、マーカーの保存と同じ鍵の中で読む."""
        with self.mlock:
            return load_state(self.project, key)

    def tab_summary(self, key: str) -> dict:
        """タブの見出しの中身。マーカーの本数は、画面で選んでいる fps（表示の状態。既定 23.976）で打つフレームの数.

        まだ開いていない書き出した曲のマーカーの状態は、元の曲から写したもの（保存はしない。写すのは書き出した曲を初めて開いたとき）。
        """
        if key and not self.file(key).is_file():
            raise ProjectError(f"書き出した曲 {key} のファイルがありません")
        d = self.data(key)
        with self.mlock:
            st = load_state(self.project, key, save=False)
        fps = fps_of(self.project.snapshot().get("view", {}).get(key, {}).get("fps", 23.976))
        n = len(to_frames([m["t"] for m in merged(d, st)], st.lead, fps))
        return dict(key=key, label=key or self.project.song.stem, url=self.tab_url(key), duration=d["duration"],
                    markers=n, applied=st.applied is not None and st.applied == state_hash(d, st))

    def summary(self) -> dict:
        """プロジェクトの見出しとタブの一覧。開けない書き出した曲（ファイルを消したなど）は missing のタブにして、ほかのタブは出す."""
        s = self.project.snapshot()
        tabs = []
        for k in [""] + list(s.get("cuts", {})):
            try:
                tabs.append(self.tab_summary(k))
            except (ProjectError, OSError, RuntimeError, ValueError, KeyError) as e:
                if not k:
                    raise  # 元の曲が開けなければプロジェクトごと開けない
                tabs.append(dict(key=k, label=k, url=self.tab_url(k), missing=True, error=str(e)))
        return dict(name=self.project.root.name, song=s["song"], last_tab=s.get("last_tab", ""), edit=s["edit"],
                    previews=[self.card(p) for p in s.get("previews", [])], tabs=tabs, view=s.get("view", {}))

    def tab_url(self, key: str) -> str:
        return tab_url(self.base, key)

    def last_tab_url(self) -> str:
        """最後に開いたタブの URL。そのタブが開けなければ元の曲."""
        key = self.project.snapshot().get("last_tab", "")
        return self.tab_url(key if self.opens(key) else "")

    def card(self, p: dict) -> dict:
        return dict(p["card"], id=p["id"], url=f"{self.base}preview/{p['id']}.flac", settings=p["settings"])

    def payload(self, key: str) -> dict:
        if key and not self.file(key).is_file():  # 読み込み済みの解析が残っていても、ファイルを消した書き出した曲は開かない
            raise ProjectError(f"書き出した曲 {key} のファイルがありません")
        p = dict(self.data(key))
        p.update(self.view(key))
        st = self.marker_state(key)
        summary = self.summary()
        view = summary.pop("view").get(key, {})
        summary.pop("edit"), summary.pop("previews")  # 切る設定と試聴はカット画面の payload が持つ
        p.update(key=key, name=key or self.project.song.stem, src="audio", base=self.base, project=summary,
                 markers=dict(st.to_dict(), state_hash=state_hash(self.data(key), st)), view=view)
        return p

    # 自動保存の順番 ----------------------------------------------------------------------
    def in_order(self, dest: str, page, seq, write):
        """画面の自動保存を、画面の中で作った順にだけ書く。古い番号が後から届いたら書かずに None を返す.

        画面は自動保存のたびに、開いた画面ごとの名前（page）と、その画面の中で増えていく番号（seq）を付けて送る。
        閉じる・リロードの直前の送信（sendBeacon）は、送っている途中の前の保存を待てないので、届く順が逆になりうる。
        宛先（edit / markers:<タブ> / view:<タブ>）ごとに、同じ画面から書いた最後の番号より大きいものだけを書く。
        別の画面（開き直した画面など）の番号とは比べない。page と seq の無い要求はそのまま書く。
        """
        with self._seq_locks.setdefault(dest, threading.Lock()):
            if page is None or seq is None:
                return write()
            seen = self._seqs.setdefault(dest, {})
            if seq <= seen.get(page, -1):
                return None
            r = write()
            seen[page] = seq
            return r

    # マーカー --------------------------------------------------------------------------
    def save_markers(self, key: str, st: MarkerState) -> dict:
        """受けた状態を保存する（applied はディスクの値を残す）."""
        with self.mlock:
            save_state(self.project, key, st, keep_applied=True)
        return dict(state_hash=state_hash(self.data(key), st), applied=st.applied)

    def apply(self, key: str, st: MarkerState) -> dict:
        with self.mlock:
            self.save_markers(key, st)
            try:
                r = apply_resolve(self.project, key, self.file(key), self.data(key), st, resolve=self.resolve)
            except RuntimeError as e:
                raise ValueError(str(e)) from None
            cur = load_state(self.project, key)
        return dict(r, state_hash=state_hash(self.data(key), cur), applied=cur.applied)

    # プレビュー -------------------------------------------------------------------------------
    def make_preview(self, settings: dict) -> dict:
        """設定どおりにつなぎ、前のプレビューと音が違えば previews/<id>.flac に置いて previews に記録する."""
        if not settings["remove"] and not settings["trim"]:
            raise ValueError("削除する範囲がありません")
        self._ensure_extra_stems(settings["mute"])
        with self.cut_lock:
            c = self.cutter()
            out, joins, keep = c.render(settings["remove"], settings["mute"], settings["search"], settings["xfade_ms"],
                                        settings["trim"])
            with tempfile.TemporaryDirectory() as td:
                wav = Path(td) / "cut.wav"
                c.write(out, wav)
                h = file_sha1(wav)
            previews = self.project.snapshot().get("previews", [])
            same = next((p["id"] for p in previews if p["hash"] == h), None)
            if same:
                dst = self.project.previews_dir / f"{same}.flac"
                if not dst.is_file():  # 音声を消したプレビューは、同じ音（ハッシュが同じ）なので今つないだ音で置き直す
                    self._write_flac(c, out, dst)
                return dict(same=same)
            pid = str(max((int(p["id"]) for p in previews), default=0) + 1)
            self._write_flac(c, out, self.project.previews_dir / f"{pid}.flac")
            card = dict(duration=out.shape[1] / c.sr, joins=joins, kept=keep, peaks=_peaks_of(out.mean(0)[::5]),
                        trimmed=list(c.trimmed), name=default_name(self.project.song.stem, **settings))
            entry = dict(id=pid, settings=settings, hash=h, keep=[[float(a), float(b)] for a, b in keep],
                         head_cut=float(c.head_cut), joins=joins, card=card)
            self.project.update(lambda s: s.setdefault("previews", []).append(entry))
        return self.card(entry)

    def _ensure_extra_stems(self, mute: list[str]) -> None:
        """mute が htdemucs_6s の楽器を含み、その分離音が無ければ、作業プロセスに作らせて終わるまで待つ.

        重い分離をサーバーのプロセスでしない。cut_lock の外で待つので、ほかのつなぎ直しを止めない。
        """
        if not any(m.split(":")[0] in analysis.STEMS6 for m in mute):
            return
        if analysis.stems_ready(self.project, "htdemucs_6s"):
            return
        jobs = self.jobs_of()
        if jobs is None:
            raise ValueError("このサーバーでは分離できません")
        job = jobs.submit("stems", self.project.root.resolve(), "htdemucs_6s")
        jobs.wait(job)
        if job.status != "done":
            lines = [x for x in (job.error or "").splitlines() if x.strip()]
            raise ValueError(f"分離に失敗しました: {lines[-1] if lines else '原因不明'}")

    @staticmethod
    def _write_flac(c: Cutter, out, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.tmp.flac")
        c.write(out, tmp)
        tmp.replace(dst)

    def preview_file(self, pid: str) -> Path:
        """プレビューの音声 previews/<id>.flac。消えていれば作り直し方を添えた ProjectError."""
        self.preview(pid)
        f = self.project.previews_dir / f"{pid}.flac"
        if not f.is_file():
            raise ProjectError(f"プレビュー {pid} の音声がありません: previews/{pid}.flac"
                               "（同じ設定でもう一度「プレビューを作る」と置き直す）")
        return f

    def preview(self, pid: str) -> dict:
        p = next((p for p in self.project.snapshot().get("previews", []) if p["id"] == pid), None)
        if p is None:
            raise KeyError(f"プレビュー {pid} はありません")
        return p

    def save_preview(self, pid: str) -> dict:
        p = self.preview(pid)
        src = self.preview_file(pid)
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "cut.wav"
            flac_to_wav(src, wav)  # 整数のまま移す（浮動小数を通すと丸めで CLI の cut とバイト列が変わる）
            dst, written = save_cut(self.project, wav, p["settings"], p["keep"], p["head_cut"], p["joins"])
        print(f"保存: {dst}" + ("" if written else "（同じ中身のファイルがあるので書き出さなかった）"), file=sys.stderr)
        return dict(path=str(dst), written=written, tab=self.tab_url(dst.stem))

    # カット画面 ---------------------------------------------------------------------------
    # 下書き = edit.remove（おおまかな範囲）のつなぎ目を、trials のその鍵の 1 位の組に置き換えたもの。
    # 下書きは探索せず（search=False）にそのままつなぐ
    def _last_bar(self) -> int:
        return len(self.data("")["downbeats"]) - 1

    def _listen_id(self, remove: list[str], edit: dict, key: str, fp: str) -> str:
        """試聴の音の名前。同じ下書き（切る範囲・楽器・クロスフェード・無音・解析・選び方）とつなぎ目なら同じ."""
        src = [remove, list(edit["mute"]), float(edit["xfade_ms"]), bool(edit["trim"]), fp, JOIN_METHOD, key]
        return hashlib.sha1(json.dumps(src, ensure_ascii=False).encode()).hexdigest()

    @property
    def listen_dir(self) -> Path:
        return self.project.previews_dir / "listen"

    def join_payload(self) -> dict:
        """カット画面のデータ: 元の曲の解析と波形に、下書き・試したカット位置・つなぎ目・書き出した曲を足したもの."""
        import soundfile as sf

        p = dict(self.data(""))
        p.update(self.view(""))
        s = self.project.snapshot()
        edit, trials, last = s["edit"], s.get("trials", {}), self._last_bar()
        keys = draft.interior_keys(edit["remove"], last)
        # 1 位の組で作った試聴の音は、今の下書きそのものの音（下書きの範囲の並びで名前が決まる）
        remove = draft.actual_remove(edit["remove"], trials, last)
        fp = analysis.fingerprint(self.project) if any(trials.get(k) for k in keys) else ""
        joins = [dict(key=k, made=bool(trials.get(k))
                      and (self.listen_dir / f"{self._listen_id(remove, edit, k, fp)}.flac").is_file()) for k in keys]
        versions = []
        for k, info in s.get("cuts", {}).items():
            try:
                duration = sf.info(str(self.project.root / info["file"])).duration
            except (OSError, RuntimeError):
                duration = None
            versions.append(dict(key=k, label=info.get("label", k), duration=duration, pairs=info.get("pairs"),
                                 remove=info.get("remove", [])))
        p.update(edit=edit, trials=trials, joins=joins, versions=versions, base=self.base)
        return p

    def save_trials(self, key: str, lst, seen: float = 0.0, page=None, seq=None) -> list | None:
        """画面の並べ替え・メモ・削除を、鍵 key の履歴に書く。古い番号（in_order）なら書かずに None.

        受けた並びに無い組のうち、画面が最後に受けた時刻 seen より後に listen / suggest が足したものは、
        画面がまだ知らない組なので末尾に残す（seen 以前の組は画面が × で消したもの）。
        """
        lst = draft.clean_trials(lst)
        seen = float(seen)

        def write():
            def fn(s):
                cur = s.setdefault("trials", {}).get(key, [])
                rest = [t for t in cur if t.get("added", 0.0) > seen
                        and not any(draft._same(u, t["from"], t["to"]) for u in lst)]
                s["trials"][key] = lst + rest
            return self.project.update(fn)["trials"][key]

        return self.in_order("trials:" + key, page, seq, write)

    def suggest(self, key: str) -> list:
        """鍵 key の履歴が空なら、探索した組を「自動で選んだ組」として 1 位に入れる。鍵の履歴を返す."""
        s = self.project.snapshot()
        if s.get("trials", {}).get(key):
            return s["trials"][key]
        with self.cut_lock:
            frm, to = self.cutter().suggest(s["edit"]["remove"], key)

        def fn(st):
            tr = st.setdefault("trials", {})
            if not tr.get(key):
                tr[key] = draft.add_trial([], float(frm), float(to), memo="自動で選んだ組", auto=True,
                                          added=time.time())
        return self.project.update(fn)["trials"][key]

    def _suggest_missing(self) -> None:
        """今の下書きで履歴が空のつなぎ目に、探索した組を「自動で選んだ組」として入れる（suggest と同じ）."""
        s = self.project.snapshot()
        for k in draft.interior_keys(s["edit"]["remove"], self._last_bar()):
            if not s.get("trials", {}).get(k):
                self.suggest(k)

    @staticmethod
    def _draft(edit: dict, trials: dict, last: int) -> tuple[list[str], list[dict]]:
        """下書きの（実際に切る範囲の並び, つなぎ目ごとの組 [{"key","from","to"}]）.

        組が隣の範囲と接すると範囲が 1 つにまとまり、つなぎ目が減るので ValueError にする。
        """
        keys = draft.interior_keys(edit["remove"], last)
        remove = draft.actual_remove(edit["remove"], trials, last)
        spans = [(a, b) for a, b in _parse_ranges(remove) if draft._is_joint(a, b, last)]
        if len(spans) != len(keys):
            raise ValueError("つなげません: 選んだカット位置が隣のカット範囲と接して、範囲が 1 つにまとまります。カット位置か範囲を変えてください")
        return remove, [{"key": k, "from": float(a), "to": float(b)} for k, (a, b) in zip(keys, spans)]

    def listen(self, key: str, frm: float, to: float) -> dict:
        """下書きのつなぎ目 key だけを組 frm-to に置き換えてつなぎ、そのつなぎ目の前後 4 秒を試聴の音にする.

        曲全体を書き出しと同じ方法でつないでから切り出すので、同じ組の並びで書き出した曲のその部分とサンプル単位で同じ。
        同じ下書きの音が既にあれば作らない。つなげなければ ValueError（履歴は変えない）。
        """
        frm, to = float(frm), float(to)
        edit, last = self.project.snapshot()["edit"], self._last_bar()
        if key not in draft.interior_keys(edit["remove"], last):
            raise ValueError(f"カット範囲 {key} は今の下書きにありません")
        if not 0 < frm < to < last:
            raise ValueError(f"組 {frm:g}-{to:g} はつなげません: 小節 0〜{last} の内側で、前が後ろより先になるように")
        self._ensure_extra_stems(edit["mute"])
        self._suggest_missing()
        with self.cut_lock:
            s = self.project.snapshot()
            edit = s["edit"]
            keys = draft.interior_keys(edit["remove"], last)
            if key not in keys:
                raise ValueError(f"カット範囲 {key} は今の下書きにありません")
            trials = dict(s.get("trials", {}), **{key: [{"from": frm, "to": to}]})
            remove, _ = self._draft(edit, trials, last)
            lid = self._listen_id(remove, edit, key, analysis.fingerprint(self.project))
            dst, meta = self.listen_dir / f"{lid}.flac", self.listen_dir / f"{lid}.json"
            if dst.is_file() and meta.is_file():
                info = json.loads(meta.read_text(encoding="utf-8"))
                os.utime(dst)  # 使った音を新しいものとして残す
            else:
                c = self.cutter()
                out, joins, _ = c.render(remove, edit["mute"], False, edit["xfade_ms"], edit["trim"])
                j = joins[keys.index(key)]
                n = out.shape[1]
                s0 = min(max(int(round((j["t_out"] - 4.0) * c.sr)), 0), n)
                s1 = min(max(int(round((j["t_out"] + 4.0) * c.sr)), s0), n)
                self._write_flac(c, out[:, s0:s1], dst)
                info = dict(offset=j["t_out"] - s0 / c.sr, warnings=list(j.get("warnings", [])))
                write_json_atomic(meta, info)
                self._prune_listen()

        def fn(st):
            tr = st.setdefault("trials", {})
            tr[key] = draft.add_trial(tr.get(key, []), frm, to, added=time.time())
        trials = self.project.update(fn)["trials"][key]
        return dict(url=f"listen/{lid}.flac", offset=info["offset"], trials=trials, warnings=info["warnings"])

    def _prune_listen(self, keep: int = 50) -> None:
        """試聴の音を新しい順に keep 個だけ残す."""
        files = sorted(self.listen_dir.glob("*.flac"), key=lambda f: f.stat().st_mtime, reverse=True)
        for f in files[keep:]:
            f.unlink(missing_ok=True)
            f.with_suffix(".json").unlink(missing_ok=True)

    def listen_file(self, lid: str) -> Path:
        f = self.listen_dir / f"{lid}.flac"
        if not f.is_file():
            raise ProjectError(f"試聴の音 {lid} はありません（もう一度「作って聴く」と作り直す）")
        return f

    def save_version(self, label: str) -> dict:
        """今の下書きを探索せずにつなぎ、名前 label と各つなぎ目の組を付けて曲を書き出す."""
        edit = self.project.snapshot()["edit"]
        self._ensure_extra_stems(edit["mute"])
        self._suggest_missing()
        with self.cut_lock:
            s = self.project.snapshot()
            edit = s["edit"]
            remove, pairs = self._draft(edit, s.get("trials", {}), self._last_bar())
            if not remove and not edit["trim"]:
                raise ValueError("削除する範囲がありません")
            settings = dict(remove=remove, mute=list(edit["mute"]), search=False, trim=bool(edit["trim"]),
                            xfade_ms=float(edit["xfade_ms"]))
            c = self.cutter()
            out, joins, keep = c.render(remove, settings["mute"], False, settings["xfade_ms"], settings["trim"])
            with tempfile.TemporaryDirectory() as td:
                wav = Path(td) / "cut.wav"
                c.write(out, wav)
                dst, written = save_cut(self.project, wav, settings, keep, c.head_cut, joins, label=str(label),
                                        pairs=pairs)
        print(f"保存: {dst}" + ("" if written else "（同じ中身のファイルがあるので書き出さなかった）"), file=sys.stderr)
        trials = {p["key"]: s.get("trials", {}).get(p["key"], []) for p in pairs}  # 自動の組を足した分も含めた各つなぎ目の履歴
        return dict(path=str(dst), written=written, tab=self.tab_url(dst.stem), pairs=pairs, trials=trials)

    def restore(self, cut_key: str) -> dict:
        """書き出した曲の下書きへ戻す: おおまかな範囲と詳細設定をその曲の値にし、書き出しに使った組を各つなぎ目の 1 位にする."""
        info = self.project.snapshot()["cuts"][cut_key]
        rough, pairs = draft.restore(info, self._last_bar())

        def fn(s):
            s["edit"] = dict(remove=rough, mute=list(info.get("mute", [])), search=bool(info.get("search", True)),
                             trim=bool(info.get("trim", True)), xfade_ms=float(info.get("xfade_ms", 20.0)))
            tr = s.setdefault("trials", {})
            for k, (a, b) in pairs.items():
                tr[k] = draft.promote_trial(tr.get(k, []), float(a), float(b))
        s = self.project.update(fn)
        return dict(edit=s["edit"], trials=s["trials"])


class ProjectGone(Exception):
    """登録簿にある id のプロジェクトが、記録したルートに無い（移した・消した・プロジェクトでなくなった）."""


class Hub:
    """サーバーが開いているプロジェクト。登録簿の id からプロジェクトを解き、ルートごとに App を 1 つだけ持つ.

    App は作り直さない（自動保存の順番の番号や、つなぎ直しの鍵を、そのプロジェクトの間でいつも同じものにする）。
    解析の状態はメモリに持たず、聞かれるたびに analysis.json と待ち行列（jobs）から決める。
    """

    def __init__(self, registry: Registry, resolve=None, *, jobs=None):
        self.registry = registry
        self.resolve = resolve  # App へ渡す Resolve の代わりのオブジェクト
        self.jobs = jobs  # 解析と分離の待ち行列（JobQueue）。None なら解析を入れられない
        self._lock = threading.Lock()
        self._apps: dict[Path, App] = {}  # プロジェクトのルート → App
        self._roots: dict[str, Path] = {}  # id → プロジェクトのルート
        self.last: str | None = None  # 最後に開いたプロジェクトの id

    def _app(self, pid: str, root: Path, project: Project | None = None) -> App:
        """ルートの App。無ければ作る（呼ぶ側がロックを持つ）。ルートにプロジェクトが無ければ ProjectGone."""
        root = root.resolve()
        self._roots[pid] = root
        if project is None and not (root / "project.json").is_file():
            raise ProjectGone(f"プロジェクトが見つかりません（移したか消した）: {root}")
        if root not in self._apps:
            try:
                project = project or Project.open(root)
            except ProjectError as e:
                raise ProjectGone(f"プロジェクトが見つかりません（{e}）") from None
            self._apps[root] = App(project, self.resolve, base=f"/p/{quote(pid)}/", jobs_of=lambda: self.jobs)
        return self._apps[root]

    def app(self, pid: str) -> App:
        """id のプロジェクトの App。メモリに無い id は登録簿を読み直して解く.

        知らない id なら KeyError、ルートにプロジェクトが無ければ ProjectGone。
        """
        return self._app_root(pid)[0]

    def _app_root(self, pid: str) -> tuple[App, Path]:
        """id のプロジェクトの App とルート（resolve 済み。待ち行列にはいつもこのルートを渡す）."""
        with self._lock:
            root = self._roots.get(pid) or self.registry.resolve(pid)
            if root is None:
                raise KeyError(f"プロジェクト {pid} はありません")
            app = self._app(pid, root)
            return app, self._roots[pid]

    def _register(self, project: Project) -> tuple[str, App]:
        pid = self.registry.record(project.root)
        with self._lock:
            app = self._app(pid, project.root, project)
            self.last = pid
        return pid, app

    def open(self, project: Project, tab: str) -> str:
        """プロジェクトを登録簿へ記録し、開くタブの URL（パス）を返す."""
        return self._register(project)[1].tab_url(tab)

    # 開く・解析 ------------------------------------------------------------------------
    def analysis_state(self, pid: str) -> dict:
        """解析の状態 {"status", "stage", "error"}.

        status は ready（analysis.json があって読める）/ frozen_error（あるのに読めない。作り直さない）/
        queued・running・failed（待ち行列の解析の作業）/ missing（どれでもない）。
        """
        app, root = self._app_root(pid)
        if (app.project.analysis_dir / "analysis.json").exists():
            try:
                analysis.load(app.project)
            except ProjectError as e:
                return dict(status="frozen_error", stage=None, error=str(e))
            return dict(status="ready", stage=None, error=None)
        job = self.jobs.state(root) if self.jobs is not None else None
        if job and job["kind"] == "analyze" and job["status"] in ("queued", "running", "failed"):
            return dict(status=job["status"], stage=job["stage"], error=job["error"])
        return dict(status="missing", stage=None, error=None)

    def analyze(self, pid: str) -> dict:
        """解析が無い・失敗したときだけ待ち行列へ入れ、解析の状態を返す。凍結の不備なら ProjectError."""
        st = self.analysis_state(pid)
        if st["status"] == "frozen_error":
            raise ProjectError(st["error"])
        if st["status"] in ("missing", "failed"):
            if self.jobs is None:
                raise ProjectError("このサーバーでは解析できません（beatcut analyze で解析してから開く）")
            self.jobs.submit("analyze", self._app_root(pid)[1])
            st = self.analysis_state(pid)
        return st

    def _opened(self, pid: str, app: App, tab: str) -> dict:
        st = self.analysis_state(pid)
        if st["status"] in ("missing", "failed") and self.jobs is not None:
            st = self.analyze(pid)
        return dict(id=pid, url=app.tab_url(tab), analysis=st)

    def open_input(self, path: Path) -> dict:
        """曲・プロジェクト・書き出した曲のパスを開く（resolve_input と同じ扱い）。要れば解析を待ち行列へ入れる."""
        project, tab, _ = resolve_input(path)
        pid, app = self._register(project)
        return self._opened(pid, app, tab)

    def open_id(self, pid: str, tab: str | None = None) -> dict:
        """登録簿にある id のプロジェクトを開く。tab を省くと最後に見ていたタブ、開けないタブなら元の曲."""
        app = self.app(pid)
        if tab is None:
            tab = app.project.snapshot().get("last_tab", "")
        if not app.opens(tab):
            tab = ""
        pid, app = self._register(app.project)
        return self._opened(pid, app, tab)

    def job_states(self) -> list[dict]:
        """待ち行列にある（あった）作業の状態。プロジェクトの id を添える."""
        if self.jobs is None:
            return []
        with self._lock:
            roots = list(self._roots.items())
        out = []
        for pid, root in roots:
            st = self.jobs.state(root)
            if st is not None:
                out.append(dict(st, id=pid))
        return out


def _byte_range(header: str, size: int) -> tuple[int, int] | None:
    """Range ヘッダー（bytes=a-b / a- / -n の 1 つ）を（頭, 終わり）にする。読めない・満たせないなら None.

    終わりがファイルの外なら size-1 までに詰める。
    """
    m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", header)
    if not m or not (m.group(1) or m.group(2)):
        return None
    a, b = m.groups()
    if a:
        start, end = int(a), min(int(b), size - 1) if b else size - 1
    else:
        n = int(b)
        if n == 0:
            return None
        start, end = max(size - n, 0), size - 1
    return (start, end) if start <= end and start < size else None


def make_server(port: int, hub: Hub, *, jobs=None, picker=None) -> ThreadingHTTPServer:
    """127.0.0.1:port で待ち受けるサーバー（port=0 なら空いている所）。プロジェクトは hub が持つ.

    picker はファイルのダイアログ（無ければ NoPicker で、ダイアログを出せない扱い）。
    """
    if picker is None:
        picker = NoPicker()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body: bytes, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _text(self, code, msg):
            self._send(code, msg.encode(), "text/plain; charset=utf-8")

        def _redirect(self, code, loc):
            self.send_response(code)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def _file(self, path: Path, ctype):
            # <audio> のシークには Range 要求への応答が要る
            size = path.stat().st_size
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            if rng:
                r = _byte_range(rng, size)
                if r is None:  # 読めない・満たせない範囲
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start, end = r
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                remain = end - start + 1
                while remain > 0:
                    chunk = f.read(min(1 << 20, remain))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    remain -= len(chunk)

        def _fail(self, send):
            """失敗を返す。返している途中で接続が切れていれば何もしない."""
            try:
                send()
            except OSError:
                pass

        def _allowed(self, post=False):
            """この画面からの要求だけを受け付ける.

            127.0.0.1 で待ち受けても、ブラウザで開いたほかのサイトからは要求を送れる（Host を書き換える
            DNS rebinding や、フォームのクロスオリジン送信）。Host と Origin がこのサーバーであることを確かめ、
            POST は Content-Type を application/json に限る（ほかのサイトからこれを付けて送るにはプリフライトが
            要り、このサーバーは CORS を許可しないので、ブラウザが送らない）。
            """
            port = self.server.server_address[1]
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            ok = self.headers.get("Host", "") in hosts
            if post:
                origin = self.headers.get("Origin")
                ok = ok and (origin is None or origin in {f"http://{h}" for h in hosts}) and \
                    self.headers.get("Content-Type", "").split(";")[0].strip() == "application/json"
            if not ok:
                self._send(403, b"forbidden", "text/plain")
            return ok

        def _tab(self, path):
            """/o/… と /v/<stem>/… を（タブのキー, タブの中のパス）に分ける。タブの外なら None."""
            m = re.fullmatch(r"/o(/.*)?", path) or re.fullmatch(r"/v/([^/]+)(/.*)?", path)
            if not m:
                return None
            key = "" if path.startswith("/o") else unquote(m.group(1))
            return key, m.groups()[-1]

        def _body(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("要求の形が違います")
            return body

        @staticmethod
        def _order(body: dict):
            """自動保存の本文から、画面の名前と番号（App.in_order）を取り除いて返す."""
            page, seq = body.pop("_page", None), body.pop("_seq", None)
            if page is not None and (not isinstance(seq, int) or isinstance(seq, bool)):
                raise ValueError("自動保存の番号の形が違います")
            return (str(page), seq) if page is not None else (None, None)

        def _html(self, code, page: str):
            self._send(code, page.encode(), "text/html; charset=utf-8")

        def do_GET(self):
            if not self._allowed():
                return
            path = self.path.split("?")[0]
            try:
                if path == "/":
                    self._html(200, START.read_text(encoding="utf-8"))
                elif path == "/common.js":
                    self._send(200, COMMON.read_bytes(), "application/javascript; charset=utf-8")
                elif path == "/favicon.svg":
                    self._send(200, FAVICON.read_bytes(), "image/svg+xml")
                elif path == "/api/status":
                    self._json(dict(service="beatcut", api=API_VERSION, instance=self.server.instance,
                                    jobs=hub.job_states(), picker=picker.available,
                                    picking=picker.busy))
                elif path == "/api/recent":
                    self._json(dict(projects=hub.registry.recent()))
                elif (r := self._project(path)) is not None:
                    if r:
                        self._get_project(*r)
                else:
                    self._text(404, "not found")
            except ProjectGone as e:
                self._html(404, _gone_page(str(e)))
            except (ProjectError, KeyError) as e:
                self._text(404 if isinstance(e, KeyError) else 500, f"開けません: {e}")
            except (OSError, RuntimeError, ValueError) as e:
                msg = f"開けません: {e}"
                self._fail(lambda: self._text(500, msg))

        def _project(self, path):
            """/p/<id>… を（id, App, プロジェクトの中のパス）に分ける.

            プロジェクトの外なら None。知らない id なら 404 を返して () を返す。ルートにプロジェクトが
            無ければ ProjectGone。
            """
            m = re.fullmatch(r"/p/([^/]+)(/.*)?", path)
            if not m:
                return None
            pid = unquote(m.group(1))
            try:
                app = hub.app(pid)
            except KeyError:
                self._text(404, "not found")
                return ()
            return pid, app, m.group(2)

        def _get_project(self, pid, app: App, path):
            if path is None:
                self._redirect(301, app.base)
            elif path == "/":
                self._redirect(302, app.last_tab_url())
            elif path == "/api/project":
                self._json(app.summary())
            elif m := re.fullmatch(r"/preview/(\d+)\.flac", path):
                try:
                    f = app.preview_file(m.group(1))
                except ProjectError as e:
                    self._text(404, f"開けません: {e}")
                    return
                self._file(f, "audio/flac")
            elif m := re.fullmatch(r"/listen/([0-9a-f]{40})\.flac", path):
                try:
                    f = app.listen_file(m.group(1))
                except ProjectError as e:
                    self._text(404, f"開けません: {e}")
                    return
                self._file(f, "audio/flac")
            elif m := re.fullmatch(r"/join(/|/index\.html)?", path):
                self._get_join(pid, app, m.group(1))
            elif t := self._tab(path):
                self._get_tab(pid, app, *t)
            else:
                self._text(404, "not found")

        def _get_join(self, pid, app: App, sub):
            if sub is None:  # 画面の中の相対パスが解決できるよう、/ で終わる形へ
                self._redirect(301, self.path.split("?")[0] + "/")
                return
            st = hub.analysis_state(pid)
            if st["status"] != "ready":  # タブと同じ、解析の状態の画面
                name = app.project.root.name
                self._html(200, _fill(STATUS_PAGE, name, dict(id=pid, name=name, analysis=st)))
                return
            page = _render(dict(app.join_payload(), name=app.project.song.stem), JOIN)
            app.project.update(lambda s: s.__setitem__("last_tab", JOIN_TAB))
            self._html(200, page)

        def _get_tab(self, pid, app: App, key, sub):
            if not app.has(key):
                self._text(404, "not found")
            elif sub is None:  # 画面の中の相対パスが解決できるよう、/ で終わる形へ
                self._redirect(301, self.path.split("?")[0] + "/")
            elif sub in ("/", "/index.html"):
                st = hub.analysis_state(pid)
                if st["status"] != "ready":  # 解析の状態の画面（GET では待ち行列へ入れない）
                    name = app.project.root.name
                    self._html(200, _fill(STATUS_PAGE, name, dict(id=pid, name=name, analysis=st)))
                    return
                page = _render(app.payload(key))
                app.project.update(lambda s: s.__setitem__("last_tab", key))
                self._send(200, page.encode(), "text/html; charset=utf-8")
            elif sub == "/audio":
                f = app.file(key)
                ext = f.suffix.lower().lstrip(".")
                self._file(f, AUDIO_TYPES.get(ext, "audio/" + ext))
            elif sub == "/api/markers":
                st = app.marker_state(key)
                self._json(dict(st.to_dict(), state_hash=state_hash(app.data(key), st)))
            else:
                self._text(404, "not found")

        def do_POST(self):
            if not self._allowed(post=True):
                return
            path = self.path.split("?")[0]
            try:
                if path in ("/api/open", "/api/analyze", "/api/recent/hide", "/api/pick"):
                    self._post_api(path, self._body())
                    return
                r = self._project(path)
                if r is None:
                    self._text(404, "not found")
                elif r:
                    self._post_project(*r[1:], self._body())
            except ProjectGone as e:
                self._json(dict(error=str(e)), 404)
            except (ValueError, KeyError, TypeError, ProjectError) as e:
                self._json(dict(error=str(e)), 400)
            except (OSError, RuntimeError) as e:
                err = dict(error=f"サーバーで失敗しました: {e}")
                self._fail(lambda: self._json(err, 500))

        def _pick(self, body):
            kind = body.get("kind")
            if kind not in KINDS:
                raise ValueError("kind は song か project です")
            if not picker.available:
                raise ValueError("この環境ではダイアログを出せません")
            try:
                chosen = picker.pick(kind)
            except PickerBusy as e:
                self._json(dict(error=str(e)), 409)
                return
            if chosen is None:
                self._json(dict(cancelled=True))
                return
            if kind == "project" and enclosing_project(chosen) is None:
                raise ValueError(f"{chosen.name} はプロジェクト（<曲名>.beatcut のフォルダ）ではありません")
            if kind == "song" and not chosen.is_file():
                raise ValueError(f"{chosen.name} は曲のファイルではありません")
            self._json(hub.open_input(chosen))

        def _post_api(self, path, body):
            if path == "/api/pick":
                self._pick(body)
                return
            pid = str(body.get("id", ""))
            if path == "/api/recent/hide":
                hub.registry.hide(pid)
                self._json(dict(ok=True))
                return
            try:
                hub.app(pid)
            except KeyError as e:
                self._json(dict(error=e.args[0]), 404)
                return
            if path == "/api/open":
                tab = body.get("tab")
                self._json(hub.open_id(pid, None if tab is None else str(tab)))
            else:
                self._json(dict(analysis=hub.analyze(pid)))

        def _post_project(self, app: App, path, body):
            if path == "/api/edit":
                order = self._order(body)
                edit = _settings(body)
                done = app.in_order("edit", *order,
                                    lambda: app.project.update(lambda s: s.__setitem__("edit", edit)))
                self._json(dict(ok=True, stale=done is None))
            elif path == "/api/cut":
                self._json(app.make_preview(_settings(body)))
            elif path == "/api/save":
                self._json(app.save_preview(str(body["id"])))
            elif path == "/api/trials":  # 画面はつなぎ目ごとに ?k=<鍵> を付けて送る。鍵は本文から読む
                order = self._order(body)
                seen = body.get("seen", 0.0)
                if isinstance(seen, bool) or not isinstance(seen, (int, float)):
                    raise ValueError("seen は数で指定してください")
                r = app.save_trials(str(body["key"]), body.get("trials"), seen, *order)
                self._json(dict(trials=r) if r is not None else dict(stale=True))
            elif path == "/api/suggest":
                self._json(dict(trials=app.suggest(str(body["key"]))))
            elif path == "/api/listen":
                self._json(app.listen(str(body["key"]), _number(body, "from"), _number(body, "to")))
            elif path == "/api/version":
                self._json(app.save_version(str(body.get("label", ""))))
            elif path == "/api/restore":
                self._json(app.restore(str(body["key"])))
            elif path and (t := self._tab(path)) and app.has(t[0]):
                self._post_tab(app, *t, body)
            else:
                self._text(404, "not found")

        def _post_tab(self, app: App, key, sub, body):
            project = app.project
            if sub == "/api/markers":
                order = self._order(body)
                st = _state(body)
                r = app.in_order(f"markers:{key}", *order, lambda: app.save_markers(key, st))
                self._json(r if r is not None else dict(stale=True))
            elif sub == "/api/resolve":
                self._json(app.apply(key, _state(body.get("state"))))
            elif sub == "/api/export":
                st = _state(body.get("state"))
                app.save_markers(key, st)
                edl, csv = export(project, key, app.data(key), st, fps_of(body.get("fps", 24000 / 1001)),
                                  str(body.get("start", "01:00:00:00")), float(body.get("offset", 0.0)))
                self._json(dict(edl=edl.relative_to(project.root).as_posix(),
                                csv=csv.relative_to(project.root).as_posix()))
            elif sub == "/api/view":
                order = self._order(body)
                done = app.in_order(f"view:{key}", *order,
                                    lambda: project.update(lambda s: s.setdefault("view", {}).__setitem__(key, body)))
                self._json(dict(ok=True, stale=done is None))
            else:
                self._text(404, "not found")

    if jobs is None:
        jobs = hub.jobs
    elif hub.jobs is None:
        hub.jobs = jobs
    elif hub.jobs is not jobs:
        raise ValueError("hub と make_server に別の待ち行列が渡されました")
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.hub, srv.jobs, srv.picker = hub, jobs, picker
    srv.instance = uuid.uuid4().hex  # このサーバーの名乗り（起動ごとに変わる）
    return srv


class _StopSignals:
    """SIGTERM / SIGINT を受けたことを received に覚える。抜けるときにハンドラを元へ戻す.

    ハンドラは印を立てるだけで、ロックも例外も使わない（どこで割り込んでも止まらない）。シグナルを受けられるのは
    メインスレッドだけなので、ほかのスレッドで入ったときは何もしない。
    """

    def __init__(self):
        self.received = False
        self._saved = {}

    def _handle(self, signum, frame):
        self.received = True

    def __enter__(self):
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                self._saved[sig] = signal.signal(sig, self._handle)
        return self

    def __exit__(self, *exc):
        for sig, handler in self._saved.items():
            signal.signal(sig, handler)


def serve_until_stopped(srv: ThreadingHTTPServer, stop: threading.Event,
                        signals: _StopSignals | None = None) -> None:
    """stop が立つか SIGTERM / SIGINT を受けるまで待ち受け、受け付けを止め → 待ち行列を止め → HTTP を閉じる.

    signals は呼ぶ側が先に入れたシグナルの受け口（無ければここで入れ、戻るときに外す）。
    """
    with contextlib.nullcontext(signals) if signals is not None else _StopSignals() as sigs:
        t = threading.Thread(target=srv.serve_forever, name="beatcut-http", daemon=True)
        t.start()
        while not sigs.received and not stop.wait(0.2):
            pass
        srv.shutdown()
        t.join()
        if srv.jobs is not None:
            srv.jobs.stop()
        srv.server_close()


def _protocol_stdout() -> TextIO:
    """標準出力をアプリとのやり取りだけに使う。fd 1 を標準エラーへ向け、元の標準出力は返すハンドルだけが持つ.

    fd 1 は戻さない（プロセスが終わるまで標準エラーを向いたまま）。serve --app で起動した、そのためだけのプロセスで使う。
    """
    sys.stdout.flush()
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    return out


def serve(port: int = 8765, *, project: Project | None = None, tab: str = "", open_browser: bool = True,
          app_mode: bool = False) -> None:
    """複数のプロジェクトを開くサーバーを 127.0.0.1:port で起動し、終わるまで戻らない.

    起動時に、前のサーバーが残した作業プロセスを止める。project を渡すと登録簿へ記録し、ブラウザでそのタブを
    開く（渡さなければ開始画面）。SIGTERM / SIGINT で終わる（serve_until_stopped）。
    app_mode はアプリの子として動くとき。標準入出力をアプリとのやり取り（AppPicker）に使い、待ち受けたら
    {"op": "ready", "instance": …} を知らせる。標準入力の EOF（アプリが終わった）でも終わる。メッセージは標準エラーにだけ書き、ブラウザはアプリが開く。
    待ち受けられなければ OSError。
    """
    with _StopSignals() as sigs:
        _serve(port, project, tab, open_browser, app_mode, sigs)


def _serve(port, project, tab, open_browser, app_mode, sigs):
    import webbrowser

    stop = threading.Event()
    if app_mode:
        # sys.stdin とは別のハンドルで読む。読み取りのスレッドが止まったまま終わっても、終わりの片付けが
        # sys.stdin のバッファに触れて止まらない
        inp = io.TextIOWrapper(os.fdopen(os.dup(0), "rb"), encoding="utf-8", errors="replace")
        picker = default_picker(True, inp, _protocol_stdout(), on_eof=stop.set)
        open_browser = False
    else:
        picker = default_picker(False, sys.stdin, sys.stdout)
    reaped = reap_leftovers()
    if reaped:
        print(f"beatcut: 前のサーバーが残した作業プロセスを {reaped} 個止めました", file=sys.stderr)
    queue = JobQueue()
    hub = Hub(Registry(), jobs=queue)
    try:
        srv = make_server(port, hub, picker=picker)
    except BaseException:
        queue.stop()
        raise
    try:
        origin = f"http://127.0.0.1:{srv.server_address[1]}"
        how = "" if app_mode else "（Ctrl-C で終了）"
        print(f"beatcut: {origin}/ で待ち受けています{how}", file=sys.stderr, flush=True)
        if app_mode:
            picker.send(dict(op="ready", instance=srv.instance))  # アプリは /api/status の名乗りと照らし合わせる
        url = f"{origin}/"
        if project is not None:
            url = origin + hub.open(project, tab)
            print(f"→ {url}（プロジェクト {project.root}）", file=sys.stderr, flush=True)
        if open_browser:
            webbrowser.open(url)
    except BaseException:
        srv.server_close()
        queue.stop()
        raise
    serve_until_stopped(srv, stop, sigs)
