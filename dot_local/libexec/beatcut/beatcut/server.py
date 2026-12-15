"""解析の画面とローカルの HTTP サーバー."""

from __future__ import annotations

import html
import json
import os
import re
import sys
from pathlib import Path

from .analysis import _peaks, _peaks_of, _save_picks, _picks_path, _spectrogram
from .cutter import Cutter, default_name, save_cut, song_data
from .markers import MarkerState, apply_resolve
from .project import Project, file_sha1


# 画面の HTML（CSS と JavaScript も含む）。chezmoi で ~/.local/libexec/beatcut/page.html に置く。
# __TITLE__ と __DATA__ を曲名と解析結果に置き換えて使う
PAGE = Path(__file__).resolve().parent.parent / "page.html"


def _payload(data, song: Path, src: str, server=False):
    """画面に埋め込むデータ（解析結果に波形・スペクトログラムを足したもの）."""
    payload = dict(data)
    payload["peaks"] = _peaks(song)
    if data.get("hits"):  # 音ハメを選ぶ拡大波形用（5ms ごと）
        payload["peaks_fine"] = _peaks(song, int(data["duration"] * 200))
        payload["spec"] = _spectrogram(song)
    payload["src"] = src
    payload["server"] = server
    payload["name"] = song.stem
    return payload


def _render(payload):
    return PAGE.read_text(encoding="utf-8").replace("__TITLE__", html.escape(payload["name"])).replace(
        "__DATA__", json.dumps(payload, ensure_ascii=False).replace("</", "<\\/"))


def _page(data, song: Path, src: str, server=False):
    return _render(_payload(data, song, src, server))


def _write_html(path: Path, data, song: Path):
    path.write_text(_page(data, song, os.path.relpath(song, path.parent)), encoding="utf-8")


def serve(args):
    """解析の画面に削除範囲の編集とプレビューを付けて、ローカルの HTTP サーバーで開く.

    / は渡した曲の画面。画面で保存したファイルは /v/<ファイル名（拡張子なし）>/ に、そのファイルの切り替え点・音ハメを
    選ぶ画面を開く（初めて開いたときに作る）。渡した曲が切った版なら、切り替え点・音ハメの画面だけを開く（削除の編集は
    しない）。プレビューの版は音が変わったときだけ増やす（同じ音なら前の版を指す）。
    """
    import shutil
    import tempfile
    from urllib.parse import quote, unquote
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    song = Path(args.song).resolve()
    print("解析結果を読み込んでいます…", file=sys.stderr)
    data = song_data(song)
    project, _ = Project.for_input(song)
    cutter = None if "cut_from" in data else Cutter(project)
    # 画面ごとの曲・解析・HTML。"" が渡した曲、ほかは保存したファイル（キーはファイル名の拡張子なし）
    # 画面の HTML は開くたびに、そのときの音ハメの点を入れて作る（保存した点が読み込み直しで戻らないように）
    views = {"": dict(song=song, data=data, payload=_payload(data, song, "audio/original", server=True))}
    tmp = Path(tempfile.mkdtemp(prefix="beatcut-"))
    previews = {}
    saved = {}  # 画面で保存したファイル: ファイル名の拡張子なし → パス
    lock = threading.Lock()
    vlock = threading.Lock()

    def view_of(key):
        if key in views:
            return views[key]
        if key not in saved:
            return None
        with vlock:
            if key not in views:
                dst = saved[key]
                print(f"{dst.name} の切り替え点の画面を作っています…", file=sys.stderr)
                d = song_data(dst)
                views[key] = dict(song=dst, data=d, payload=_payload(d, dst, "audio/original", server=True))
        return views[key]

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

        def _file(self, path: Path, ctype):
            # <audio> のシークには Range 要求への応答が要る
            size = path.stat().st_size
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            if rng and rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-")
                start = int(a) if a else max(size - int(b), 0)
                end = int(b) if a and b else size - 1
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

        def _route(self):
            """要求のパスを（画面, 画面の中のパス）に分ける。/v/<版>/… は保存した版の画面、ほかは渡した曲の画面."""
            path = self.path.split("?")[0]
            if not path.startswith("/v/"):
                return views[""], path
            _, _, key, *rest = path.split("/", 3)
            return view_of(unquote(key)), "/" + (rest[0] if rest else "")

        def do_GET(self):
            if not self._allowed():
                return
            path = self.path.split("?")[0]
            if re.fullmatch(r"/v/[^/]+", path):  # 画面の中の相対パスが解決できるよう、/ で終わる形へ
                self.send_response(301)
                self.send_header("Location", path + "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            try:
                v, path = self._route()
            except Exception as e:  # 保存した版の画面を作れなかった
                self._send(500, f"この版の画面を作れません: {e}".encode(), "text/plain; charset=utf-8")
                return
            if v is None:
                self._send(404, b"not found", "text/plain")
            elif path in ("/", "/index.html"):
                self._send(200, _render(dict(v["payload"], picks=v["data"].get("picks", []))).encode(), "text/html; charset=utf-8")
            elif path == "/audio/original":
                ext = v["song"].suffix.lower().lstrip(".")
                self._file(v["song"], {"flac": "audio/flac", "wav": "audio/wav", "mp3": "audio/mpeg"}.get(ext, "audio/" + ext))
            elif path.startswith("/preview/") and v is views[""]:
                pid = path.split("/")[-1].split(".")[0]
                if pid in previews:
                    self._file(previews[pid]["path"], "audio/wav")
                else:
                    self._send(404, b"not found", "text/plain")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if not self._allowed(post=True):
                return
            try:
                v, path = self._route()
                if v is None:
                    self._send(404, b"not found", "text/plain")
                    return
                vsong, vdata = v["song"], v["data"]
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("要求の形が違います")
                if path in ("/api/cut", "/api/save") and (v is not views[""] or cutter is None):
                    raise ValueError("切った版はこの画面では切れません。元の曲の画面で切ってください")
                if path == "/api/cut":
                    remove = [r for r in body.get("remove", []) if r]
                    mute = [m for m in body.get("mute", []) if m]
                    settings = dict(remove=remove, mute=mute, search=bool(body.get("search", True)),
                                    trim=bool(body.get("trim", True)), xfade_ms=float(body.get("xfade_ms", 20)))
                    if not remove and not settings["trim"]:
                        raise ValueError("削除する範囲がありません")
                    with lock:
                        out, joins, keep = cutter.render(remove, mute, settings["search"], settings["xfade_ms"],
                                                         settings["trim"])
                        trimmed, head_cut = cutter.trimmed, cutter.head_cut
                        pid = str(len(previews) + 1)
                        wav = tmp / f"{pid}.wav"
                        cutter.write(out, wav)
                        h = file_sha1(wav)
                        same = next((k for k, p in previews.items() if p["hash"] == h), None)
                        if same:  # 前の版と同じ音なので、版を増やさずその版を指す
                            wav.unlink()
                            self._json(dict(same=same))
                            return
                        name = default_name(song.stem, **settings)
                        previews[pid] = dict(path=wav, name=name, keep=keep, head_cut=head_cut, settings=settings,
                                             joins=joins, hash=h)
                    self._json(dict(id=pid, url=f"/preview/{pid}.wav", duration=out.shape[1] / cutter.sr,
                                    joins=joins, kept=keep, peaks=_peaks_of(out.mean(0)[::5]), trimmed=trimmed,
                                    name=name))
                elif path == "/api/resolve":
                    try:
                        hits = body.get("every") == "hits"
                        if hits:
                            vdata["picks"] = _save_picks(vsong, body.get("picks") or [])
                            if "cut_from" in vdata:
                                vdata["cut_from"]["picks_from_song"] = False
                        st = MarkerState(interval="none" if hits else body.get("every", "bar"),
                                         align=body.get("align", "attack"), lead=float(body.get("lead", 1)),
                                         picks=vdata["picks"] if hits else [])
                        key = "" if vsong == project.song else vsong.stem
                        r = apply_resolve(project, key, vsong, vdata, st)
                    except RuntimeError as e:
                        raise ValueError(str(e))
                    self._json(r)
                elif path == "/api/picks":
                    vdata["picks"] = _save_picks(vsong, body.get("picks") or [])
                    if "cut_from" in vdata:
                        vdata["cut_from"]["picks_from_song"] = False
                    self._json(dict(path=str(_picks_path(vsong)), n=len(vdata["picks"])))
                elif path == "/api/save":
                    pid = str(body["id"])
                    pv = previews[pid]
                    # プロジェクトの cuts/ に中身のハッシュ付きの名前で置き（同じ音なら書かない）、切り替え点・音ハメを
                    # 選ぶ画面（/v/<ファイル名>/）のために、元の曲のどこを使っているかを project.json に残す
                    dst, written = save_cut(project, pv["path"], pv["settings"], pv["keep"], pv["head_cut"],
                                            pv["joins"])
                    saved[dst.stem] = dst
                    print(f"保存: {dst}" + ("" if written else "（同じ中身のファイルがあるので書き出さなかった）"),
                          file=sys.stderr)
                    self._json(dict(path=str(dst), written=written, beats=f"/v/{quote(dst.stem)}/"))
                else:
                    self._send(404, b"not found", "text/plain")
            except (ValueError, KeyError) as e:
                self._json(dict(error=str(e)), 400)

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"→ {url}（Ctrl-C で終了。保存先 {project.cuts_dir}）", file=sys.stderr)
    if not args.no_open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

