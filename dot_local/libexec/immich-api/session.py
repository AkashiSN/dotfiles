"""ログインセッション（login / logout / status）と、その保存。

保存するのは期限付きの「子」トークンだけ。ブラウザ OAuth で得た「親」トークンは、
子を作る間だけメモリに置き、どこにも書かない。
"""

import datetime
import http.server
import json
import os
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

import client

DEVICE_OS = "immich-api"
CALLBACK_PAGE = "ログインを受け取りました。このタブは閉じてかまいません。"


class LoginError(client.ApiError):
    """ログインを完了できなかった（HTTP の失敗ではない）。"""

    def __init__(self, message):
        super().__init__(0, message)


def state_dir():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return Path(base) / "immich-api"


def _state_file():
    return state_dir() / "session.json"


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def parse_time(text):
    t = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def remaining_s(state):
    return (parse_time(state["expiresAt"]) - _now()).total_seconds()


def save(state):
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".session.")  # mkstemp は 0600 で作る
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, _state_file())
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _remove_state():
    try:
        _state_file().unlink()
    except FileNotFoundError:
        pass


def load(url):
    """url 用の state を返す（`expired` を足す）。無い・壊れている・別の url なら None。"""
    try:
        state = json.loads(_state_file().read_text())
        if not isinstance(state, dict) or state.get("url") != url:
            return None
        if not (state.get("token") and state.get("parentSessionId")):
            return None
        state["expired"] = remaining_s(state) <= 0
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return state


def _cookies(headers):
    jar = {}
    for line in headers.get("set-cookie", "").splitlines():
        name, _, rest = line.partition("=")
        if name.strip():
            jar[name.strip()] = rest.split(";", 1)[0]
    return jar


def _wait_for_callback(port, timeout_s, start_browser):
    """127.0.0.1:port で /callback を 1 回待つ。戻りのクエリ（dict）を返す。"""
    got = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        # 何も送らない接続（ブラウザの先行接続）に待ちぼうけさせられないよう、読み取りに期限を付ける。
        timeout = 5

        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = urllib.parse.urlsplit(self.path)
            if parts.path != "/callback":
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            got["path"] = self.path
            got["query"] = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
            data = CALLBACK_PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    try:
        server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        raise LoginError("ポート %d で待ち受けられません（使用中？ IMMICH_API_PORT で変えられます）: %s" % (port, e)) from None
    try:
        # ブラウザを開く関数が戻りの GET を待つ場合に備えて、別スレッドで呼ぶ。
        threading.Thread(target=start_browser, daemon=True).start()
        deadline = time.monotonic() + timeout_s
        while "path" not in got:
            left = deadline - time.monotonic()
            if left <= 0:
                raise LoginError("%d 秒待ちましたが、ブラウザからの戻りがありませんでした" % timeout_s)
            server.timeout = left
            server.handle_request()
    finally:
        server.server_close()
    return got


def _open(open_browser, url):
    try:
        open_browser(url)
    except Exception:  # noqa: BLE001  開けなくても、URL を手で開けば続けられる
        pass


def login(url, *, duration_s, port, open_browser, timeout_s=180):
    """ブラウザ OAuth でログインし、期限付きの子セッションを保存して state を返す。"""
    previous = load(url)
    if previous and not previous["expired"]:
        # 前回の親子を溜めない。失敗しても続ける。
        try:
            client.Client(url, previous["token"]).request("DELETE", "/sessions/" + previous["parentSessionId"])
        except client.ApiError:
            pass

    redirect = "http://127.0.0.1:%d/callback" % port
    anon = client.Client(url, None)
    auth = anon.request("POST", "/oauth/authorize", {"redirectUri": redirect})
    cookies = _cookies(anon.last_headers)
    if not isinstance(auth, dict) or not auth.get("url"):
        raise LoginError("Immich が認可 URL を返しませんでした（OAuth が有効か確認してください）")

    got = _wait_for_callback(port, timeout_s, lambda: _open(open_browser, auth["url"]))
    query = got["query"]
    if "error" in query:
        raise LoginError("IdP がログインを拒否しました: %s %s" % (query["error"], query.get("error_description", "")))
    if not cookies.get("immich_oauth_state") or query.get("state") != cookies["immich_oauth_state"]:
        raise LoginError("戻りの state が一致しません。ログインを中止しました")

    login_res = anon.request(
        "POST",
        "/oauth/callback",
        {"url": "http://127.0.0.1:%d%s" % (port, got["path"]), "state": query["state"],
         "codeVerifier": cookies.get("immich_oauth_code_verifier")},
        cookies=cookies,
    )
    if not isinstance(login_res, dict) or not isinstance(login_res.get("accessToken"), str):
        raise LoginError("Immich のログイン応答に accessToken がありません")
    parent = client.Client(url, login_res["accessToken"])
    try:
        sessions = parent.request("GET", "/sessions")
        if not isinstance(sessions, list):
            raise LoginError("セッション一覧の応答が想定と違います")
        parent_id = next((s["id"] for s in sessions if isinstance(s, dict) and s.get("current")), None)
        if not parent_id:
            raise LoginError("親セッションの id を特定できませんでした")
        child = parent.request(
            "POST", "/sessions", {"duration": duration_s, "deviceType": "CLI", "deviceOS": DEVICE_OS}
        )
        if not isinstance(child, dict) or not child.get("token") or not child.get("id"):
            raise LoginError("セッション作成の応答に token / id がありません")
        expires_at = child.get("expiresAt") or (_now() + datetime.timedelta(seconds=duration_s)).isoformat()
        state = {
            "url": url,
            "token": child["token"],
            "sessionId": child["id"],
            "parentSessionId": parent_id,
            "expiresAt": expires_at,
            "userName": login_res.get("name"),
            "userEmail": login_res.get("userEmail"),
        }
        save(state)
    except BaseException:
        # 子を保存できないなら親だけが残る。残さない。
        try:
            parent.request("POST", "/auth/logout")
        except client.ApiError:
            pass
        raise
    return state


def logout(url):
    """親セッションを消して state を捨てる。

    "deleted" / "expired"（期限切れか 401 で親を消せなかった） / "gone"（サーバに親が無い 404） / "none"。
    """
    state = load(url)
    if state is None:
        return "none"
    result = "expired"
    if not state["expired"]:
        try:
            client.Client(url, state["token"]).request("DELETE", "/sessions/" + state["parentSessionId"])
            result = "deleted"
        except client.AuthError:
            pass
        except client.ApiError as e:
            if e.status != 404:
                raise
            result = "gone"
    _remove_state()
    return result


def status(url):
    """ログイン状況。`valid` はサーバが今のトークンを通すか（401 なら False）。"""
    state = load(url)
    if state is None:
        return {"loggedIn": False, "expired": False}
    if state["expired"]:
        return {"loggedIn": False, "expired": True, "userName": state.get("userName"),
                "userEmail": state.get("userEmail"), "expiresAt": state["expiresAt"]}
    try:
        client.Client(url, state["token"]).request("GET", "/users/me")
        valid = True
    except client.AuthError:
        valid = False
    return {
        "loggedIn": True,
        "expired": False,
        "valid": valid,
        "userName": state.get("userName"),
        "userEmail": state.get("userEmail"),
        "expiresAt": state["expiresAt"],
        "remainingS": remaining_s(state),
    }
