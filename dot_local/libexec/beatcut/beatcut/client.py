"""ポートで動いているサーバーを見分け、beatcut のサーバーならプロジェクトを開いてもらう.

HTTP は 127.0.0.1 へ直接繋ぎ、リダイレクトは追わない。Host はサーバーの守り（_allowed）が求める 127.0.0.1:<port>。
"""

from __future__ import annotations

import http.client
import json

from .server import API_VERSION


class _Unreachable(Exception):
    """繋がらない（誰も待ち受けていない・時間切れ）."""


class _Silent(Exception):
    """繋がったが、時間内に答えない."""


def _request(port: int, method: str, path: str, body: dict | None = None,
             timeout: float = 1.0) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        try:
            conn.connect()
        except OSError as e:
            raise _Unreachable(str(e)) from None
        headers = {"Host": f"127.0.0.1:{port}"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def _get_json(port: int, path: str, timeout: float):
    """200 で JSON が返れば中身、そうでなければ None。繋がらなければ _Unreachable、答えなければ _Silent."""
    try:
        status, data = _request(port, "GET", path, timeout=timeout)
    except TimeoutError:
        raise _Silent from None
    except (OSError, http.client.HTTPException):
        return None
    if status != 200:
        return None
    try:
        return json.loads(data)
    except ValueError:
        return None


def probe(port: int, timeout: float = 1.0) -> tuple[str, dict | None]:
    """port で動いているものを見分ける.

    "beatcut"（名乗りが合う。名乗りも返す）/ "old"（beatcut だが api の版が違う、または /api/status の無い
    1 つのプロジェクトだけを開くサーバー）/ "other"（答えるが beatcut ではない）/ "busy"（繋がるが時間内に
    答えない）/ "none"（繋がらない）。
    """
    try:
        st = _get_json(port, "/api/status", timeout)
        if isinstance(st, dict) and "service" in st:
            if st["service"] != "beatcut":
                return "other", None
            return ("beatcut", st) if st.get("api") == API_VERSION else ("old", st)
        project = _get_json(port, "/api/project", timeout)
    except _Unreachable:
        return "none", None
    except _Silent:
        return "busy", None
    if isinstance(project, dict) and "tabs" in project:
        return "old", None
    return "other", None


def open_remote(port: int, pid: str, tab: str, timeout: float = 30.0) -> dict:
    """動いているサーバーに、登録簿の id のプロジェクトを開いてもらう（POST /api/open）。{"id", "url", "analysis"} を返す."""
    try:
        status, data = _request(port, "POST", "/api/open", dict(id=pid, tab=tab), timeout=timeout)
    except (_Unreachable, OSError, http.client.HTTPException) as e:
        raise RuntimeError(f"ポート {port} のサーバーと話せませんでした（{e}）") from None
    try:
        out = json.loads(data)
    except ValueError:
        out = None
    if not 200 <= status < 300 or not isinstance(out, dict):
        msg = out.get("error") if isinstance(out, dict) else None
        raise RuntimeError(msg or data.decode("utf-8", "replace").strip() or f"HTTP {status}")
    return out
