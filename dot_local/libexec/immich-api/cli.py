"""immich-api のコマンドライン入口。"""

import argparse
import json
import os
import sys

# -I はスクリプトのディレクトリを sys.path に入れないので、自分で足す。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import client  # noqa: E402

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_AUTH = 0, 1, 2, 3


def _token_for(url):
    """url 用に保存済みのトークンを返す。無ければ None。"""
    return None


def _usage_error(message):
    print("immich-api: " + message, file=sys.stderr)
    return EXIT_USAGE


def _parse(argv):
    parser = argparse.ArgumentParser(prog="immich-api", description="Immich の API を呼ぶ")
    parser.add_argument("method", help="GET / POST / PUT / PATCH / DELETE")
    parser.add_argument("path", help="/albums や /api/albums")
    parser.add_argument("body", nargs="?", help="JSON、または - で標準入力から読む")
    parser.add_argument("-o", "--output", help="バイナリ応答の保存先")
    return parser.parse_args(argv)


def _raw_call(args, base_url):
    body = None
    if args.body is not None:
        text = sys.stdin.read() if args.body == "-" else args.body
        try:
            body = json.loads(text)
        except ValueError as e:
            return _usage_error("本体が JSON ではありません: %s" % e)
    c = client.Client(base_url, _token_for(base_url))
    try:
        payload = c.request(args.method.upper(), args.path, body, raw=True)
    except client.AuthError:
        print("HTTP 401: 未ログイン、または期限切れです。`immich-api login` してください", file=sys.stderr)
        return EXIT_AUTH
    except client.TransportError as e:
        print("immich-api: 接続できません: %s" % e, file=sys.stderr)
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


def main(argv):
    try:
        args = _parse(argv)
    except SystemExit as e:
        return EXIT_OK if e.code in (0, None) else EXIT_USAGE
    raw_url = os.environ.get("IMMICH_URL", "").strip()
    if not raw_url:
        return _usage_error(
            "IMMICH_URL が未設定です。次のように設定してください:\n  export IMMICH_URL=https://photos.example.com"
        )
    return _raw_call(args, client.normalize_url(raw_url))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
