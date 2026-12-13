"""immich-api のコマンドライン入口。"""

import argparse
import datetime
import json
import os
import sys
import webbrowser

# -I はスクリプトのディレクトリを sys.path に入れないので、自分で足す。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import client  # noqa: E402
import guard  # noqa: E402
import session  # noqa: E402
import timeutil  # noqa: E402

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_AUTH = 0, 1, 2, 3
DEFAULT_PORT = 8765
DEFAULT_DURATION = "12h"
JST = datetime.timezone(datetime.timedelta(hours=9))
SESSION_COMMANDS = ("login", "logout", "status")


def _token_for(url):
    """url 用に保存済みのトークンを返す。無ければ None。"""
    state = session.load(url)
    return state["token"] if state and not state["expired"] else None


def _usage_error(message):
    print("immich-api: " + message, file=sys.stderr)
    return EXIT_USAGE


def _parse(argv):
    parser = argparse.ArgumentParser(prog="immich-api", description="Immich の API を呼ぶ")
    parser.add_argument("method", help="GET / POST / PUT / PATCH / DELETE")
    parser.add_argument("path", help="/albums や /api/albums")
    parser.add_argument("body", nargs="?", help="JSON、または - で標準入力から読む")
    parser.add_argument("-o", "--output", help="バイナリ応答の保存先")
    parser.add_argument("--force", action="store_true", help="取り返しのつかない呼び出しのガードを外す")
    return parser.parse_args(argv)


def _raw_call(args, base_url):
    body = None
    if args.body is not None:
        text = sys.stdin.read() if args.body == "-" else args.body
        try:
            body = json.loads(text)
        except ValueError as e:
            return _usage_error("本体が JSON ではありません: %s" % e)
    method = args.method.upper()
    if not args.force:
        reason = guard.check_raw(method, args.path, body)
        if reason:
            print("immich-api: %s。実行するなら --force を付けてください（何も送っていません）" % reason, file=sys.stderr)
            return EXIT_ERROR
    state = session.load(base_url)
    if state and state["expired"]:
        print("immich-api: ログインの期限が切れています。`immich-api login` してください", file=sys.stderr)
        return EXIT_AUTH
    c = client.Client(base_url, _token_for(base_url))
    try:
        if not args.force and guard.needs_trash(method, args.path, body):
            guard.ensure_trash_enabled(c)
        payload = c.request(method, args.path, body, raw=True)
    except client.AuthError:
        print("HTTP 401: 未ログイン、または期限切れです。`immich-api login` してください", file=sys.stderr)
        return EXIT_AUTH
    except client.TransportError as e:
        print("immich-api: 接続できません: %s" % e, file=sys.stderr)
        return EXIT_ERROR
    except guard.TrashDisabled as e:
        print("immich-api: %s。実行するなら --force を付けてください（何も送っていません）" % e, file=sys.stderr)
        return EXIT_ERROR
    except client.ApiError as e:
        print("HTTP %d: %s" % (e.status, e), file=sys.stderr)
        return EXIT_ERROR
    ctype = c.last_headers.get("content-type", "")
    if payload and "json" not in ctype:
        if not args.output:
            return _usage_error("応答は JSON ではありません（%s）。-o <file> で保存先を指定してください" % (ctype or "不明"))
        try:
            with open(args.output, "wb") as fh:
                fh.write(payload)
        except OSError as e:
            print("immich-api: %s に書き込めません: %s" % (args.output, e), file=sys.stderr)
            return EXIT_ERROR
        return EXIT_OK
    if payload.strip():
        print(json.dumps(json.loads(payload), ensure_ascii=False, indent=2))
    return EXIT_OK


def _jst(text):
    return session.parse_time(text).astimezone(JST).strftime("%Y-%m-%d %H:%M +09:00")


def _fmt_remaining(seconds):
    minutes = int(seconds // 60)
    return "%d時間%02d分" % (minutes // 60, minutes % 60)


def _who(state):
    return "%s (%s)" % (state.get("userName") or "?", state.get("userEmail") or "?")


def _login(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api login", description="ブラウザでログインし、期限付きトークンを保存する")
    parser.add_argument("--duration", default=DEFAULT_DURATION, help="30m / 12h / 7d / 秒数（既定 12h）")
    parser.add_argument("--no-browser", action="store_true", help="ブラウザを開かず、認可 URL を表示するだけ")
    args = parser.parse_args(argv)
    try:
        duration_s = timeutil.parse_duration(args.duration)
    except ValueError as e:
        return _usage_error(str(e))
    try:
        port = int(os.environ.get("IMMICH_API_PORT") or DEFAULT_PORT)
    except ValueError:
        return _usage_error("IMMICH_API_PORT は数字で指定してください")

    def open_browser(url):
        if args.no_browser or not webbrowser.open(url):
            print("次の URL をブラウザで開いてログインしてください:\n  " + url, flush=True)

    try:
        state = session.login(base_url, duration_s=duration_s, port=port, open_browser=open_browser)
    except client.AuthError as e:
        print("immich-api: ログインに失敗しました: %s" % e, file=sys.stderr)
        return EXIT_ERROR
    except client.TransportError as e:
        print("immich-api: 接続できません: %s" % e, file=sys.stderr)
        return EXIT_ERROR
    except session.LoginError as e:
        print("immich-api: %s" % e, file=sys.stderr)
        return EXIT_ERROR
    except client.ApiError as e:
        print("HTTP %d: %s" % (e.status, e), file=sys.stderr)
        return EXIT_ERROR
    except OSError as e:
        print("immich-api: ログイン情報を保存できません: %s" % e, file=sys.stderr)
        return EXIT_ERROR
    print("ログインしました: %s\n期限: %s" % (_who(state), _jst(state["expiresAt"])))
    return EXIT_OK


def _logout(base_url):
    try:
        result = session.logout(base_url)
    except client.ApiError as e:
        print("immich-api: ログアウトできませんでした: %s" % e, file=sys.stderr)
        return EXIT_ERROR
    if result == "none":
        print("ログインしていません")
    elif result == "expired":
        print(
            "期限が切れていたため、保存した情報だけを消しました。"
            "Immich の 設定 → ログイン中のデバイス から、残っているセッションを消してください"
        )
    else:
        print("ログアウトしました")
    return EXIT_OK


def _status(base_url):
    try:
        st = session.status(base_url)
    except client.ApiError as e:
        print("immich-api: 状態を確かめられません: %s" % e, file=sys.stderr)
        return EXIT_ERROR
    if st["expired"]:
        print("ログインの期限が切れています（%s）。`immich-api login` してください" % _jst(st["expiresAt"]))
        return EXIT_AUTH
    if not st["loggedIn"]:
        print("ログインしていません。`immich-api login` してください")
        return EXIT_AUTH
    print("ユーザ: %s" % _who(st))
    print("期限: %s（残り %s）" % (_jst(st["expiresAt"]), _fmt_remaining(st["remainingS"])))
    if not st["valid"]:
        print("サーバがこのトークンを受け付けません。`immich-api login` してください")
        return EXIT_AUTH
    print("サーバ: 通ります")
    return EXIT_OK


def main(argv):
    if argv and argv[0] in SESSION_COMMANDS:
        return _session_command(argv)
    try:
        args = _parse(argv)
    except SystemExit as e:
        return EXIT_OK if e.code in (0, None) else EXIT_USAGE
    base_url = _base_url()
    if base_url is None:
        return EXIT_USAGE
    return _raw_call(args, base_url)


def _base_url():
    raw_url = os.environ.get("IMMICH_URL", "").strip()
    if not raw_url:
        _usage_error("IMMICH_URL が未設定です。次のように設定してください:\n  export IMMICH_URL=https://photos.example.com")
        return None
    return client.normalize_url(raw_url)


def _session_command(argv):
    base_url = _base_url()
    if base_url is None:
        return EXIT_USAGE
    name, rest = argv[0], argv[1:]
    try:
        if name == "login":
            return _login(rest, base_url)
        parser = argparse.ArgumentParser(prog="immich-api " + name)
        parser.parse_args(rest)
    except SystemExit as e:
        return EXIT_OK if e.code in (0, None) else EXIT_USAGE
    return _logout(base_url) if name == "logout" else _status(base_url)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
