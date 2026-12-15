"""プロジェクトの画面とローカルの HTTP サーバー.

1 つのサーバーで複数のプロジェクトを扱う。プロジェクトの画面・API・音声はすべて /p/<id>/ の下に置く（id は登録簿の
短い id）。タブは元の曲（キー ""、/p/<id>/o/）と保存した版（キーは版の stem、/p/<id>/v/<stem>/）。
画面で変えたもの（削除の編集・作った版・マーカーの状態・表示の状態・最後に開いたタブ）は、そのたびにプロジェクトへ保存する。
"""

from __future__ import annotations

import html
import json
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

from . import analysis
from .analysis import _peaks_of
from .cutter import Cutter, cut_data, default_name, flac_to_wav, save_cut
from .markers import (INTERVALS, MarkerState, apply_resolve, export, fps_of, load_state, merged, save_state,
                      state_hash, to_frames)
from .project import Project, ProjectError, file_sha1
from .registry import Registry

# 画面の HTML（CSS と JavaScript も含む）。chezmoi で ~/.local/libexec/beatcut/page.html に置く。
# __TITLE__ と __DATA__ をタブの名前と埋め込むデータに置き換えて使う
PAGE = Path(__file__).resolve().parent.parent / "page.html"
AUDIO_TYPES = {"flac": "audio/flac", "wav": "audio/wav", "mp3": "audio/mpeg"}


def tab_url(base: str, key: str) -> str:
    """プロジェクトの下（base は /p/<id>/）のタブの URL."""
    return base + ("o/" if not key else f"v/{quote(key)}/")


def _render(payload: dict) -> str:
    return PAGE.read_text(encoding="utf-8").replace("__TITLE__", html.escape(payload["name"])).replace(
        "__DATA__", json.dumps(payload, ensure_ascii=False).replace("</", "<\\/"))


def _settings(body: dict) -> dict:
    """画面の削除の編集（edit と版の設定に共通の形）を検めて正規化する."""
    remove, mute = body.get("remove", []), body.get("mute", [])
    if not isinstance(remove, list) or not isinstance(mute, list):
        raise ValueError("remove / mute は文字列の並びで送ってください")
    return dict(remove=[str(r) for r in remove if r], mute=[str(m) for m in mute if m],
                search=bool(body.get("search", True)), trim=bool(body.get("trim", True)),
                xfade_ms=float(body.get("xfade_ms", 20.0)))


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

    def __init__(self, project: Project, resolve=None, base: str = "/"):
        self.project = project
        self.resolve = resolve  # None なら打つときに起動中の Resolve へ繋ぐ
        self.base = base  # このプロジェクトの URL の頭（/p/<id>/）
        self._data: dict[str, dict] = {}
        self._views: dict[str, dict] = {}
        self._cutter: Cutter | None = None
        self.lock = threading.Lock()  # 解析の読み込みとキャッシュ
        self.cut_lock = threading.Lock()  # つなぎ直しと版の番号
        self.mlock = threading.RLock()  # マーカーの状態の読み直し〜保存（applied を取りこぼさない）
        self._seq_locks: dict[str, threading.Lock] = {}  # 宛先ごとの、自動保存の順番の確かめと書き込み
        self._seqs: dict[str, dict[str, int]] = {}  # 宛先ごとの、画面ごとの最後に書いた番号

    # タブ ----------------------------------------------------------------------------
    # プロジェクトの状態は、ほかのスレッドやハンドル（CLI など）も書くので、いつも snapshot で読む
    def has(self, key: str) -> bool:
        return not key or key in self.project.snapshot().get("cuts", {})

    def opens(self, key: str) -> bool:
        """タブを開けるか（保存した版は、記録があってファイルも残っているとき）."""
        return self.has(key) and self.file(key).is_file()

    def file(self, key: str) -> Path:
        return self.project.song if not key else self.project.root / self.project.snapshot()["cuts"][key]["file"]

    def data(self, key: str) -> dict:
        with self.lock:
            if key not in self._data:
                self._data[key] = analysis.load(self.project) if not key else cut_data(self.project, key)
            return self._data[key]

    def view(self, key: str) -> dict:
        """タブの音の波形とスペクトログラム。元の曲は凍結した view.json、版はその音から作る."""
        with self.lock:
            if key not in self._views:
                self._views[key] = analysis.load_view(self.project) if not key else analysis.view_of(self.file(key))
            return self._views[key]

    def cutter(self) -> Cutter:
        if self._cutter is None:
            self._cutter = Cutter(self.project)
        return self._cutter

    def marker_state(self, key: str) -> MarkerState:
        """タブのマーカーの状態。初めて開いた版では最初の状態を書くので、マーカーの保存と同じ鍵の中で読む."""
        with self.mlock:
            return load_state(self.project, key)

    def tab_summary(self, key: str) -> dict:
        """タブの見出しの中身。マーカーの本数は、画面で選んでいる fps（表示の状態。既定 23.976）で打つフレームの数.

        まだ開いていない版のマーカーの状態は、元の曲から写したもの（保存はしない。写すのは版を初めて開いたとき）。
        """
        if key and not self.file(key).is_file():
            raise ProjectError(f"保存した版 {key} のファイルがありません")
        d = self.data(key)
        with self.mlock:
            st = load_state(self.project, key, save=False)
        fps = fps_of(self.project.snapshot().get("view", {}).get(key, {}).get("fps", 23.976))
        n = len(to_frames([m["t"] for m in merged(d, st)], st.lead, fps))
        return dict(key=key, label=key or self.project.song.stem, url=self.tab_url(key), duration=d["duration"],
                    markers=n, applied=st.applied is not None and st.applied == state_hash(d, st))

    def summary(self) -> dict:
        """プロジェクトの見出しとタブの一覧。開けない版（ファイルを消したなど）は missing のタブにして、ほかのタブは出す."""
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
        if key and not self.file(key).is_file():  # 読み込み済みの解析が残っていても、ファイルを消した版は開かない
            raise ProjectError(f"保存した版 {key} のファイルがありません")
        p = dict(self.data(key))
        p.update(self.view(key))
        st = self.marker_state(key)
        summary = self.summary()
        view = summary.pop("view").get(key, {})
        p.update(key=key, name=key or self.project.song.stem, src="audio", base=self.base, project=summary,
                 markers=dict(st.to_dict(), state_hash=state_hash(self.data(key), st)), view=view)
        if not key:
            p.update(edit=summary["edit"], previews=summary["previews"])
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

    # 版 -------------------------------------------------------------------------------
    def make_preview(self, settings: dict) -> dict:
        """設定どおりにつなぎ、前の版と音が違えば previews/<id>.flac に置いて previews に記録する."""
        if not settings["remove"] and not settings["trim"]:
            raise ValueError("削除する範囲がありません")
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
                if not dst.is_file():  # 音声を消した版は、同じ音（ハッシュが同じ）なので今つないだ音で置き直す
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

    @staticmethod
    def _write_flac(c: Cutter, out, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.tmp.flac")
        c.write(out, tmp)
        tmp.replace(dst)

    def preview_file(self, pid: str) -> Path:
        """版の音声 previews/<id>.flac。消えていれば作り直し方を添えた ProjectError."""
        self.preview(pid)
        f = self.project.previews_dir / f"{pid}.flac"
        if not f.is_file():
            raise ProjectError(f"版 {pid} の音声がありません: previews/{pid}.flac"
                               "（同じ設定でもう一度「プレビューを作る」と置き直す）")
        return f

    def preview(self, pid: str) -> dict:
        p = next((p for p in self.project.snapshot().get("previews", []) if p["id"] == pid), None)
        if p is None:
            raise KeyError(f"版 {pid} はありません")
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


class Hub:
    """サーバーが開いているプロジェクト。登録簿の id からプロジェクトを解き、ルートごとに App を 1 つだけ持つ.

    App は作り直さない（自動保存の順番の番号や、つなぎ直しの鍵を、そのプロジェクトの間でいつも同じものにする）。
    """

    def __init__(self, registry: Registry, resolve=None):
        self.registry = registry
        self.resolve = resolve  # App へ渡す Resolve の代わりのオブジェクト
        self._lock = threading.Lock()
        self._apps: dict[Path, App] = {}  # プロジェクトのルート → App
        self._roots: dict[str, Path] = {}  # id → プロジェクトのルート
        self.last: str | None = None  # 最後に開いたプロジェクトの id

    def _app(self, pid: str, root: Path, project: Project | None = None) -> App:
        """ルートの App。無ければ作る（呼ぶ側がロックを持つ）."""
        root = root.resolve()
        self._roots[pid] = root
        if root not in self._apps:
            self._apps[root] = App(project or Project.open(root), self.resolve, base=f"/p/{quote(pid)}/")
        return self._apps[root]

    def app(self, pid: str) -> App:
        """id のプロジェクトの App。メモリに無い id は登録簿を読み直して解く。知らない id なら KeyError."""
        with self._lock:
            root = self._roots.get(pid) or self.registry.resolve(pid)
            if root is None:
                raise KeyError(f"プロジェクト {pid} はありません")
            return self._app(pid, root)

    def open(self, project: Project, tab: str) -> str:
        """プロジェクトを登録簿へ記録し、開くタブの URL（パス）を返す."""
        pid = self.registry.record(project.root)
        with self._lock:
            app = self._app(pid, project.root, project)
            self.last = pid
        return app.tab_url(tab)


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
    """127.0.0.1:port で待ち受けるサーバー（port=0 なら空いている所）。プロジェクトは hub が持つ."""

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

        def do_GET(self):
            if not self._allowed():
                return
            path = self.path.split("?")[0]
            try:
                if path == "/":
                    if hub.last:
                        self._redirect(302, f"/p/{quote(hub.last)}/")
                    else:
                        self._text(200, "開いているプロジェクトはありません（beatcut <曲> で開く）")
                elif (r := self._project(path)) is not None:
                    if r:
                        self._get_project(*r)
                else:
                    self._text(404, "not found")
            except (ProjectError, KeyError) as e:
                self._text(404 if isinstance(e, KeyError) else 500, f"開けません: {e}")
            except (OSError, RuntimeError, ValueError) as e:
                msg = f"開けません: {e}"
                self._fail(lambda: self._text(500, msg))

        def _project(self, path):
            """/p/<id>… を（App, プロジェクトの中のパス）に分ける.

            プロジェクトの外なら None。知らない id なら 404 を返して () を返す。
            """
            m = re.fullmatch(r"/p/([^/]+)(/.*)?", path)
            if not m:
                return None
            try:
                app = hub.app(unquote(m.group(1)))
            except KeyError:
                self._text(404, "not found")
                return ()
            return app, m.group(2)

        def _get_project(self, app: App, path):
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
            elif t := self._tab(path):
                self._get_tab(app, *t)
            else:
                self._text(404, "not found")

        def _get_tab(self, app: App, key, sub):
            if not app.has(key):
                self._text(404, "not found")
            elif sub is None:  # 画面の中の相対パスが解決できるよう、/ で終わる形へ
                self._redirect(301, self.path.split("?")[0] + "/")
            elif sub in ("/", "/index.html"):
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
                r = self._project(path)
                if r is None:
                    self._text(404, "not found")
                elif r:
                    self._post_project(*r, self._body())
            except (ValueError, KeyError, TypeError, ProjectError) as e:
                self._json(dict(error=str(e)), 400)
            except (OSError, RuntimeError) as e:
                err = dict(error=f"サーバーで失敗しました: {e}")
                self._fail(lambda: self._json(err, 500))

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

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.hub, srv.jobs, srv.picker = hub, jobs, picker
    return srv


def serve(project: Project, tab: str, port: int = 8765, open_browser: bool = True) -> None:
    """プロジェクトの画面をローカルのサーバーで開く。tab は開くタブ（Project.for_input が決めたもの）."""
    import webbrowser

    hub = Hub(Registry())
    path = hub.open(project, tab)
    srv = make_server(port, hub)
    url = f"http://127.0.0.1:{srv.server_address[1]}{path}"
    print(f"→ {url}（Ctrl-C で終了。プロジェクト {project.root}）", file=sys.stderr)
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
