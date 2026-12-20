"""immich-api のコマンドライン入口。"""

import argparse
import collections
import datetime
import json
import os
import pathlib
import sys
import webbrowser

# -I はスクリプトのディレクトリを sys.path に入れないので、自分で足す。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import client  # noqa: E402
import dupes  # noqa: E402
import guard  # noqa: E402
import library  # noqa: E402
import offset  # noqa: E402
import offset_review  # noqa: E402
import offset_store  # noqa: E402
import session  # noqa: E402
import stacking  # noqa: E402
import takeout  # noqa: E402
import timefix  # noqa: E402
import timeutil  # noqa: E402

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_AUTH = 0, 1, 2, 3
DEFAULT_PORT = 8765
DEFAULT_DURATION = "12h"
JST = datetime.timezone(datetime.timedelta(hours=9))
SESSION_COMMANDS = ("login", "logout", "status")
EXAMPLE_COUNT = 5
TIME_EXAMPLES = 10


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
    except ValueError as e:
        return _usage_error("このパスでは送れません: %s" % e)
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
    elif result == "gone":
        print("サーバにこのログインのセッションが見つかりませんでした（既に消えています）。保存した情報だけを消しました")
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


def _check_taken(args):
    """--taken-after / --taken-before が offset 付きの日時か確かめる。不正なら使い方の誤りとして 2 を返す。"""
    for opt in ("taken_after", "taken_before"):
        value = getattr(args, opt)
        if value:
            try:
                timeutil.parse_aware(value)
            except ValueError as e:
                return _usage_error("--%s: %s" % (opt.replace("_", "-"), e))
    return None


def _stack_raw(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api stack-raw", description="JPEG と RAW の組をスタックにする（既定は表示だけ）")
    parser.add_argument("--album", action="append", default=[], metavar="ID", help="起点にするアルバム（複数可）")
    parser.add_argument("--taken-after", metavar="ISO", help="この時刻以降に撮ったものを起点にする")
    parser.add_argument("--taken-before", metavar="ISO", help="この時刻以前に撮ったものを起点にする")
    parser.add_argument("--raw-ext", default=",".join(stacking.RAW_EXTS_DEFAULT), help="RAW の拡張子（カンマ区切り）")
    parser.add_argument("--primary", choices=("jpeg", "raw"), default="jpeg", help="スタックの代表（既定 jpeg）")
    parser.add_argument("--ignore-camera", action="store_true", help="make/model を鍵に使わない")
    parser.add_argument("--json", action="store_true", help="JSON で出す")
    parser.add_argument("--apply", action="store_true", help="実際にスタックを作る")
    args = parser.parse_args(argv)
    raw_exts = tuple(e.strip().lstrip(".").upper() for e in args.raw_ext.split(",") if e.strip())
    if not raw_exts:
        return _usage_error("--raw-ext が空です")
    bad = _check_taken(args)
    if bad is not None:
        return bad

    def work(c):
        ranged = bool(args.album or args.taken_after or args.taken_before)
        start_ids = None
        if ranged:
            start_ids = set()
            for f in library.scope_filters(args.album, args.taken_after, args.taken_before):
                start_ids.update(a["id"] for a in library.search_all(c, dict(f, type="IMAGE")))
        assets = library.search_all(c, {"type": "IMAGE"})
        groups, refusals = stacking.plan(assets, start_ids, raw_exts, args.primary, args.ignore_camera)
        unknown = {i for r in refusals if r.reason == stacking.REASON_UNKNOWN_STACK for i in r.asset_ids}
        if unknown:
            # 検索が stack を省いた資産だけを 1 件ずつ確かめ、組み直す。
            _report_stack_failures(library.fill_stacks(c, [a for a in assets if a["id"] in unknown]))
            groups, refusals = stacking.plan(assets, start_ids, raw_exts, args.primary, args.ignore_camera)
        names = {a["id"]: a.get("originalFileName") or a["id"] for a in assets}
        failed = _apply_stacks(c, groups) if args.apply else []
        if args.json:
            out = {
                "groups": [{"primaryId": g.primary_id, "memberIds": list(g.member_ids), "byTime": g.by_time}
                           for g in groups],
                "refusals": [{"reason": r.reason, "assetIds": list(r.asset_ids), "key": r.key} for r in refusals],
            }
            if args.apply:
                out["applied"] = len(groups) - len(failed)
                out["failed"] = [{"primaryId": g.primary_id, "error": msg} for g, msg in failed]
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            _print_stack_plan(groups, refusals, names, args.apply, failed)
        for g, msg in failed:
            print("immich-api: %s のスタックを作れません: %s" % (names.get(g.primary_id, g.primary_id), msg), file=sys.stderr)
        return EXIT_ERROR if failed else EXIT_OK

    return _run_with_client(base_url, work)


def _apply_stacks(c, groups):
    """1 組ずつ POST /stacks する。1 組の失敗では止めず、失敗した (組, 理由) を返す。"""
    failed = []
    for g in groups:
        try:
            c.request("POST", "/stacks", {"assetIds": list(g.member_ids)})
        except client.AuthError:
            raise
        except client.ApiError as e:
            failed.append((g, "HTTP %d: %s" % (e.status, e)))
    return failed


def _print_stack_plan(groups, refusals, names, applied, failed):
    if applied:
        print("スタックを作りました: %d 組（失敗 %d 組）" % (len(groups) - len(failed), len(failed)))
    else:
        print("組める: %d 組（表示だけです。作るなら --apply）" % len(groups))
    by_time = sum(1 for g in groups if g.by_time)
    if by_time:
        # 同じ名前・カメラが複数あり、撮影時刻（2 秒以内）で相方を決めた組
        print("  うち撮影時刻で同点を割った: %d 組" % by_time)
    for g in groups[:EXAMPLE_COUNT]:
        print("  " + " + ".join(names.get(i, i) for i in g.member_ids))
    if len(groups) > EXAMPLE_COUNT:
        print("  ほか %d 組" % (len(groups) - EXAMPLE_COUNT))
    if refusals:
        counts = collections.Counter(r.reason for r in refusals)
        print("組めない: %d 件" % len(refusals))
        for reason, n in counts.items():
            print("  %s: %d 件" % (reason, n))
        for r in refusals[:EXAMPLE_COUNT]:
            print("  例 [%s] %s" % (r.reason, ", ".join(names.get(i, i) for i in r.asset_ids)))


def _time_line(a, now, then):
    fmt = lambda dt: timeutil.to_jst_str(dt) if dt else "不明"  # noqa: E731
    return "  %s: %s → %s" % (a.get("originalFileName") or a["id"], fmt(now), fmt(then))


UNCONFIRMED = "未確認（サーバでは書かれた可能性がある）"


def _save_failed_ids(name, result):
    """書けなかった資産の id を状態ディレクトリへ 0600 で書き、そのパスを返す。"""
    d = session.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    lines = ["# %s --apply で書けなかった資産の id" % name]
    for ids, msg in result.failed:
        lines += ["# 書けなかった: %s" % msg] + list(ids)
    for ids, msg in result.unconfirmed:
        lines += ["# %s: %s" % (UNCONFIRMED, msg)] + list(ids)
    if result.unsent:
        lines += ["# 送っていない（401 で止めた）"] + list(result.unsent)
    data = ("\n".join(lines) + "\n").encode()
    for n in range(100):
        path = d / ("%s-failed-%s%s.txt" % (name, stamp, "-%d" % n if n else ""))
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return path
    raise FileExistsError("%s-failed-%s*.txt" % (name, stamp))


def _report_put(result, total, label, name, additive=False):
    """一括 PUT の結果を表示し、終了コードを返す。失敗があれば id をファイルに残す。"""
    print("%sを書きました: %d 件（失敗 %d 件）" % (label, len(result.written), total - len(result.written)))
    if result.ok:
        return EXIT_OK
    for ids, msg in result.failed:
        print("immich-api: %d 件を書けません: %s" % (len(ids), msg), file=sys.stderr)
    for ids, msg in result.unconfirmed:
        print("immich-api: %d 件は%s: %s" % (len(ids), UNCONFIRMED, msg), file=sys.stderr)
    if result.unsent:
        print("immich-api: 401 を受けたため、残りの %d 件は送っていません。`immich-api login` してください"
              % len(result.unsent), file=sys.stderr)
    try:
        path = _save_failed_ids(name, result)
        print("immich-api: 書けなかった資産の id を保存しました: %s" % path, file=sys.stderr)
    except OSError as e:
        print("immich-api: id を保存できません（%s）。書けなかった資産:" % e, file=sys.stderr)
        for ids, _ in result.failed + result.unconfirmed:
            print("  " + " ".join(ids), file=sys.stderr)
        if result.unsent:
            print("  " + " ".join(result.unsent), file=sys.stderr)
    if additive:
        print("immich-api: やり直すときは、書けた %d 件を含めてもう一度実行しないでください（ずらしは足し算なので二重にずれます）。"
              "%sの資産は撮影日時を確かめてから対象に含めるか決めてください" % (len(result.written), UNCONFIRMED), file=sys.stderr)
    return EXIT_AUTH if result.auth else EXIT_ERROR


def _finish_time(c, targets, label, lines, apply_fn, args, name, additive=False):
    """表示と --apply を共通に行い、終了コードを返す。"""
    if args.apply:
        return _report_put(apply_fn(), len(targets), label, name, additive)
    print("%s: %d 件（表示だけです。書くなら --apply）" % (label, len(targets)))
    for line in lines[:TIME_EXAMPLES]:
        print(line)
    if len(lines) > TIME_EXAMPLES:
        print("  ほか %d 件" % (len(lines) - TIME_EXAMPLES))
    return EXIT_OK


def _run_with_client(base_url, work):
    """ログイン状態を確かめ、work(c) を実行して API の失敗を終了コードにする。"""
    state = session.load(base_url)
    if state and state["expired"]:
        print("immich-api: ログインの期限が切れています。`immich-api login` してください", file=sys.stderr)
        return EXIT_AUTH
    c = client.Client(base_url, _token_for(base_url))
    try:
        return work(c)
    except client.AuthError:
        print("HTTP 401: 未ログイン、または期限切れです。`immich-api login` してください", file=sys.stderr)
        return EXIT_AUTH
    except client.TransportError as e:
        print("immich-api: 接続できません: %s" % e, file=sys.stderr)
        return EXIT_ERROR
    except client.ApiError as e:
        print("HTTP %d: %s" % (e.status, e), file=sys.stderr)
        return EXIT_ERROR


def _set_time(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api set-time", description="撮影日時を指定した瞬間にする（スタックの仲間も。既定は表示だけ）")
    parser.add_argument("when", nargs="?", metavar="ISO", help="例 2019-08-12T14:03:00+09:00（オフセット必須）")
    parser.add_argument("--from", dest="from_id", metavar="ID", help="この資産の撮影日時をコピーする")
    parser.add_argument("--ids", nargs="+", default=[], metavar="ID", help="対象の資産")
    parser.add_argument("--apply", action="store_true", help="実際に書く")
    args = parser.parse_args(argv)
    if (args.when is None) == (args.from_id is None):
        return _usage_error("日時（位置引数）か --from のどちらか一方を指定してください")
    if not args.ids:
        return _usage_error("--ids を指定してください")
    value = None
    if args.when is not None:
        try:
            value = timeutil.parse_aware(args.when)
        except ValueError as e:
            return _usage_error(str(e))

    def work(c):
        try:
            targets, when = timefix.set_time_plan(c, args.ids, value, args.from_id)
        except ValueError as e:
            _report_stack_failures(getattr(e, "failures", None))
            print("immich-api: %s" % e, file=sys.stderr)
            return EXIT_ERROR
        # 日時を指定したときはそのオフセットのまま書く（壁時計の日付を変えない）。
        # --from の値はサーバが UTC へ正規化しており元のオフセットが分からないので JST で書く。
        text = timeutil.iso_jst(when) if args.from_id else timeutil.iso_keep(when)
        label = "撮影日時を %s にする" % timeutil.to_jst_str(when)
        if when.utcoffset() != datetime.timedelta(hours=9) and not args.from_id:
            label += "（%s として書く）" % text
        lines = [_time_line(a, library.current_instant(a), when) for a in targets]
        ids = [a["id"] for a in targets]
        return _finish_time(c, targets, label, lines, lambda: timefix.apply_set_time(c, ids, text), args, "set-time")

    return _run_with_client(base_url, work)


def _join_by(argv):
    out = []
    for i, a in enumerate(argv):
        if i > 0 and argv[i - 1] == "--by":
            out[-1] = "--by=" + a
        else:
            out.append(a)
    return out


def _shift_time(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api shift-time", description="撮影日時を一律にずらす（スタックの仲間も。既定は表示だけ）")
    parser.add_argument("--by", required=True, metavar="SHIFT", help="+1h30m / -90 / -2h（単位なしは分）")
    parser.add_argument("--ids", nargs="+", default=[], metavar="ID", help="対象の資産")
    parser.add_argument("--album", action="append", default=[], metavar="ID", help="対象のアルバム（複数可）")
    parser.add_argument("--taken-after", metavar="ISO", help="この時刻以降に撮ったもの")
    parser.add_argument("--taken-before", metavar="ISO", help="この時刻以前に撮ったもの")
    parser.add_argument("--apply", action="store_true", help="実際に書く")
    # `--by -1h` は argparse が別のオプションと見るので、`--by=-1h` の形にそろえる。
    argv = _join_by(argv)
    args = parser.parse_args(argv)
    try:
        minutes = timeutil.parse_shift(args.by)
    except ValueError as e:
        return _usage_error(str(e))
    bad = _check_taken(args)
    if bad is not None:
        return bad
    if not (args.ids or args.album or args.taken_after or args.taken_before):
        return _usage_error("対象を --ids / --album / --taken-after / --taken-before で指定してください")

    def work(c):
        found = timefix.fetch_assets(c, args.ids)
        if args.album or args.taken_after or args.taken_before:
            for f in library.scope_filters(args.album, args.taken_after, args.taken_before):
                found.extend(library.search_all(c, f))
        unique = {}
        for a in found:
            unique.setdefault(a["id"], a)
        try:
            targets = library.expand_stacks(c, list(unique.values()))
        except library.StackUnknown as e:
            _report_stack_failures(e.failures)
            print("immich-api: %s" % e, file=sys.stderr)
            return EXIT_ERROR
        delta = datetime.timedelta(minutes=minutes)
        lines = []
        for a in targets:
            now = library.current_instant(a)
            lines.append(_time_line(a, now, now + delta if now else None))
        ids = [a["id"] for a in targets]
        return _finish_time(c, targets, "撮影日時を %+d 分ずらす" % minutes, lines,
                            lambda: timefix.apply_shift(c, ids, minutes), args, "shift-time", additive=True)

    return _run_with_client(base_url, work)


SYNC_NOTE = "解消すると、アルバム・タグ・お気に入りなどが残す側へ同期されることがあります"


def _print_dupe_group(s):
    mark = "  ※撮影日時が食い違っています" if s["dateMismatch"] else ""
    print("[%s] %s%s" % (s["duplicateId"], "◎解消の対象" if s["target"] else "－対象外（名前か拡張子が違う）", mark))
    for a in s["assets"]:
        flags = [f for f, on in (("提案:残す", a["suggested"]), ("スタック", a["stacked"]), ("Takeout", a["takeout"])) if on]
        print("  %s  %s  %s  %s  %s%s" % (a["id"], a["name"], dupes.format_size(a["size"]), a["resolution"] or "?",
                                         a["takenJst"] or "不明", ("  (" + ", ".join(flags) + ")") if flags else ""))


def _report_stack_failures(failures):
    """スタックの確認に失敗した件数と原因を stderr に 1 行出す（失敗が無ければ何も出さない）。"""
    message = library.stack_failure_message(failures)
    if message:
        print("immich-api: %s" % message, file=sys.stderr)


def _fill_stacks(c, groups):
    """`GET /duplicates` は stack を返さないことがあるので、組の資産を library.fill_stacks で補う。"""
    _report_stack_failures(library.fill_stacks(c, [a for g in groups for a in g.get("assets") or []]))


def _dupes_list(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api dupes list", description="重複の組を一覧する")
    parser.add_argument("--json", action="store_true", help="JSON で出す")
    args = parser.parse_args(argv)

    def work(c):
        try:
            index = takeout.load_index()
        except (OSError, ValueError, KeyError) as e:
            print("immich-api: Takeout の索引を読めないため、Takeout の印は付けません: %s" % e, file=sys.stderr)
            index = None
        groups = c.request("GET", "/duplicates") or []
        _fill_stacks(c, groups)
        summaries = [dupes.summarize(g, index) for g in groups]
        if args.json:
            print(json.dumps(summaries, ensure_ascii=False, indent=2))
            return EXIT_OK
        targets = sum(1 for s in summaries if s["target"])
        print("重複の組: %d 組（解消の対象 %d 組、対象外 %d 組）" % (len(summaries), targets, len(summaries) - targets))
        for s in summaries:
            _print_dupe_group(s)
        print(SYNC_NOTE)
        return EXIT_OK

    return _run_with_client(base_url, work)


def _dupes_resolve(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api dupes resolve", description="重複の組を解消する（残す以外はゴミ箱へ。既定は表示だけ）")
    parser.add_argument("duplicate_id", nargs="?", metavar="DUPLICATE_ID", help="解消する組")
    parser.add_argument("--keep", nargs="+", default=[], metavar="ID", help="残す資産")
    parser.add_argument("--suggested", action="store_true", help="全組をサーバの提案どおりに解消する")
    parser.add_argument("--date-from", metavar="ID", help="解消の前に、この資産の撮影日時を残す側へ写す")
    parser.add_argument("--apply", action="store_true", help="実際に解消する")
    parser.add_argument("--force", action="store_true", help="ゴミ箱が無効でも実行する（完全に削除される）")
    args = parser.parse_args(argv)
    if bool(args.duplicate_id) == args.suggested:
        return _usage_error("組の id か --suggested のどちらか一方を指定してください")
    if args.duplicate_id and not args.keep:
        return _usage_error("--keep で残す資産を指定してください")
    if args.suggested and args.keep:
        return _usage_error("--suggested と --keep は一緒に使えません")
    if args.date_from and args.suggested:
        return _usage_error("--date-from は組を 1 つ指定したときだけ使えます")

    def work(c):
        groups = c.request("GET", "/duplicates") or []
        _fill_stacks(c, [g for g in groups if not args.duplicate_id or g["duplicateId"] == args.duplicate_id])
        try:
            plan, skipped = dupes.resolve_plan(groups, {args.duplicate_id: args.keep} if args.duplicate_id else None, args.suggested)
        except ValueError as e:
            return _usage_error(str(e))
        names = {a["id"]: a.get("originalFileName") or a["id"] for g in groups for a in g.get("assets") or []}
        date_ids, when = [], None
        if args.date_from:
            group = next(g for g in groups if g["duplicateId"] == args.duplicate_id)
            by_id = {a["id"]: a for a in group["assets"]}
            if args.date_from not in by_id:
                return _usage_error("--date-from の %s は組 %s の資産ではありません" % (args.date_from, args.duplicate_id))
        if args.date_from and plan:
            when = timefix._instant_of(by_id[args.date_from])
            if when is None:
                print("immich-api: %s の撮影日時を読めません（オフセット付きの値がありません）" % args.date_from, file=sys.stderr)
                return EXIT_ERROR
            kept = [by_id[i] for i in plan[0]["keepAssetIds"]]
            if any("stack" not in a for a in kept):
                print("immich-api: 残す側のスタックの有無を確かめられません", file=sys.stderr)
                return EXIT_ERROR
            date_ids = [a["id"] for a in library.expand_stacks(c, kept)]
        if args.apply and plan and not args.force:
            try:
                guard.ensure_trash_enabled(c)
            except guard.TrashDisabled as e:
                print("immich-api: %s。実行するなら --force を付けてください（何も送っていません）" % e, file=sys.stderr)
                return EXIT_ERROR
        for dup_id, reason in skipped:
            print("飛ばしました [%s]: %s" % (dup_id, reason))
        if not args.apply:
            print("解消する組: %d 組（表示だけです。解消するなら --apply）" % len(plan))
            for p in plan:
                print("  [%s] 残す: %s / ゴミ箱へ: %s" % (p["duplicateId"], ", ".join(names.get(i, i) for i in p["keepAssetIds"]),
                                                        ", ".join(names.get(i, i) for i in p["trashAssetIds"])))
            if when:
                print("  撮影日時を %s にする: %d 件" % (timeutil.to_jst_str(when), len(date_ids)))
            print(SYNC_NOTE)
            return EXIT_OK
        if not plan:
            print("解消する組はありません")
            return EXIT_OK
        if when:
            result = timefix.apply_set_time(c, date_ids, timeutil.iso_jst(when))
            if not result.ok:
                print("immich-api: 撮影日時を書けなかったため、解消はしていません", file=sys.stderr)
                return _report_put(result, len(date_ids), "撮影日時を %s にする" % timeutil.to_jst_str(when), "dupes-date-from")
        try:
            results = c.request("POST", "/duplicates/resolve", {"groups": plan})
        except client.TransportError as e:
            print("immich-api: 解消の応答がありません。サーバでは解消された可能性があります: %s。"
                  "`immich-api dupes list` で残っている組を確かめてください" % e, file=sys.stderr)
            return EXIT_ERROR
        return _report_resolve(plan, results)

    return _run_with_client(base_url, work)


def _report_resolve(plan, results):
    """`POST /duplicates/resolve` の応答（{id, success, error?} の一覧）を組の id で突き合わせて報告する。

    応答に結果の無い組は解消できたと数えず「未確認」にする。
    """
    if not isinstance(results, list):
        print("immich-api: 解消の応答が一覧ではないため、結果を確かめられません", file=sys.stderr)
        results = []
    by_id = {r["id"]: r for r in results if isinstance(r, dict) and r.get("id") is not None}
    done, bad, unknown = 0, [], []
    for p in plan:
        r = by_id.get(p["duplicateId"])
        if r is None:
            unknown.append(p["duplicateId"])
        elif r.get("success") is True:
            done += 1
        else:
            bad.append((p["duplicateId"], r.get("error") or "不明"))
    print("解消しました: %d 組（失敗 %d 組、未確認 %d 組）" % (done, len(bad), len(unknown)))
    for dup_id, error in bad:
        print("immich-api: 組 %s を解消できません: %s" % (dup_id, error), file=sys.stderr)
    for dup_id in unknown:
        print("immich-api: 組 %s は未確認です（応答に結果がありません）。`immich-api dupes list` で確かめてください" % dup_id,
              file=sys.stderr)
    print(SYNC_NOTE)
    return EXIT_ERROR if bad or unknown else EXIT_OK


def _dupes(argv, base_url):
    if argv and argv[0] == "resolve":
        return _dupes_resolve(argv[1:], base_url)
    return _dupes_list(argv[1:] if argv and argv[0] == "list" else argv, base_url)


def _fix_offset_scan(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api fix-offset scan", description="撮影時刻が 9 時間先の写真を探して保存する")
    parser.parse_args(argv)

    def work(c):
        shots = offset.shots(library.search_all(c, {"type": "IMAGE"}))
        candidates = offset.detect(shots)
        groups = offset.group(candidates, shots)
        offset_store.save(offset_store.build(shots, candidates, groups, offset_store.load()))
        print("候補: %d 件（まとまり %d 個）。保存しました: %s" % (len(candidates), len(groups), offset_store.path()))
        counts = collections.Counter((x.shot.camera, x.shot.taken.astimezone(timeutil.JST).year) for x in candidates)
        for (camera, year), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            print("  %s %d: %d 件" % (camera, year, n))
        for x in candidates[:EXAMPLE_COUNT]:
            print("  %s: %s → %s" % (x.shot.name, timeutil.to_jst_str(x.shot.taken), timeutil.to_jst_str(x.fixed)))
        if len(candidates) > EXAMPLE_COUNT:
            print("  ほか %d 件" % (len(candidates) - EXAMPLE_COUNT))
        if candidates:
            print("確認するなら `immich-api fix-offset review`")
        return EXIT_OK

    return _run_with_client(base_url, work)


def _fix_offset_review(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api fix-offset review", description="候補を前後の写真と並べて確かめるページを開く")
    parser.add_argument("--port", type=int, default=offset_review.REVIEW_PORT, help="待ち受けるポート（既定: %(default)s）")
    parser.add_argument("--no-open", action="store_true", help="ブラウザを開かず URL だけ表示する")
    args = parser.parse_args(argv)
    data = offset_store.load()
    if data is None:
        print("immich-api: 保存がありません。先に `immich-api fix-offset scan` を実行してください", file=sys.stderr)
        return EXIT_ERROR

    def work(c):
        if c.token is None:
            print("immich-api: ログインしていないので、サムネイルは出ません（`immich-api login`）", file=sys.stderr)
        page = os.path.join(os.path.dirname(os.path.abspath(__file__)), offset_review.PAGE_NAME)
        try:
            srv = offset_review.make_server(c, data, args.port, pathlib.Path(page), client.normalize_url(base_url))
        except OSError as e:
            print("immich-api: 確認ページを開けません: %s" % e, file=sys.stderr)
            return EXIT_ERROR
        url = "http://127.0.0.1:%d/%s/" % (srv.server_address[1], srv.secret)
        print("→ %s（Ctrl-C で終了）" % url, file=sys.stderr)
        if not args.no_open and not webbrowser.open(url):
            print("ブラウザを開けませんでした。上の URL を開いてください", file=sys.stderr)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
        print("確認済み: %d まとまり / 書く対象: %d 件。書くなら `immich-api fix-offset apply`"
              % (len(data.get("confirmed") or []), len(offset_store.targets(data))))
        return EXIT_OK

    return _run_with_client(base_url, work)


def _fix_offset_apply(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api fix-offset apply", description="確認済みの候補の撮影時刻を 9 時間戻す（既定は表示だけ）")
    parser.add_argument("--limit", type=int, metavar="N", help="先頭から N 件だけ書く")
    parser.add_argument("--apply", action="store_true", help="実際に書く")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        return _usage_error("--limit は 1 以上にしてください")
    data = offset_store.load()
    if data is None:
        print("immich-api: 保存がありません。先に `immich-api fix-offset scan` を実行してください", file=sys.stderr)
        return EXIT_ERROR
    ids = offset_store.targets(data)[:args.limit]

    if not args.apply:
        groups = data.get("groups") or []
        confirmed = set(data.get("confirmed") or [])
        skip = set(data.get("excluded") or []) | set(data.get("written") or [])
        open_groups = [g for g in groups if g["key"] not in confirmed]
        open_count = sum(1 for g in open_groups for i in g["candidateIds"] if i not in skip)
        print("書く: %d 件（確認済み %d まとまり。未確認 %d まとまりの %d 件は書きません）。書くなら --apply"
              % (len(ids), len(groups) - len(open_groups), len(open_groups), open_count))
        for i in ids[:TIME_EXAMPLES]:
            a = data["assets"][i]
            print("  %s: %s → %s" % (a["name"], timeutil.to_jst_str(timeutil.parse_aware(a["taken"])),
                                     timeutil.to_jst_str(timeutil.parse_aware(a["fixed"]))))
        if len(ids) > TIME_EXAMPLES:
            print("  ほか %d 件" % (len(ids) - TIME_EXAMPLES))
        return EXIT_OK

    def work(c):
        try:
            result = offset.apply_fix(c, data, ids)
        finally:
            offset_store.save(data)
        print("書きました: %d 件 / 既に直っていた: %d 件 / scan の後に変わったので飛ばした: %d 件 / 失敗: %d 件"
              % (len(result.written), len(result.already), len(result.changed), len(result.failed)))
        for i, reason in result.failed:
            print("immich-api: %s を書けません: %s" % (data["assets"][i]["name"], reason), file=sys.stderr)
        if result.aborted:
            print("immich-api: %d 件続けて失敗したので残りを試していません。打ち切り: %d 件。"
                  "サーバの様子を見てから同じコマンドを叩き直してください" % (library.ABORT_AFTER, len(result.aborted)),
                  file=sys.stderr)
        if result.auth:
            print("immich-api: 401 を受けたので止めました。`immich-api login` して同じコマンドをもう一度実行してください"
                  "（書けた分は保存済みです）", file=sys.stderr)
        print("書いたあとは `immich-api stack-raw` で組み直せます")
        return EXIT_AUTH if result.auth else EXIT_ERROR if result.failed or result.aborted else EXIT_OK

    return _run_with_client(base_url, work)


def _fix_offset(argv, base_url):
    if argv and argv[0] == "scan":
        return _fix_offset_scan(argv[1:], base_url)
    if argv and argv[0] == "review":
        return _fix_offset_review(argv[1:], base_url)
    if argv and argv[0] == "apply":
        return _fix_offset_apply(argv[1:], base_url)
    return _usage_error("使い方: immich-api fix-offset scan | review [--port N] [--no-open] | apply [--limit N] [--apply]")


COMMANDS = {"stack-raw": _stack_raw, "set-time": _set_time, "shift-time": _shift_time, "dupes": _dupes,
            "fix-offset": _fix_offset}


def _takeout_index(argv):
    parser = argparse.ArgumentParser(prog="immich-api takeout index", description="NAS で Takeout の索引を作る・進捗を見る・回収する")
    parser.add_argument("--host", default=os.environ.get("IMMICH_TAKEOUT_HOST") or "truenas", help="ssh 先（既定: $IMMICH_TAKEOUT_HOST、無ければ truenas）")
    parser.add_argument("--src", default=os.environ.get("IMMICH_TAKEOUT_SRC"), help="NAS 上の takeout-*.tgz のあるフォルダ（既定: $IMMICH_TAKEOUT_SRC）")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return EXIT_OK if e.code in (0, None) else EXIT_USAGE
    if not args.src:
        return _usage_error("--src（または IMMICH_TAKEOUT_SRC）で NAS 上の Takeout のフォルダを指定してください")
    return takeout.index_cmd(args.host, args.src)


def _print_fix_plan(plan, by_id, n_partners):
    n_date = sum(1 for e in plan if "dateTimeOriginal" in e)
    n_geo = sum(1 for e in plan if "latitude" in e)
    print("撮影日時を直す: %d 件 / 位置を入れる: %d 件（表示だけです。書くなら --apply）" % (n_date, n_geo))
    if n_partners:
        print("スタックの仲間も日時を合わせる: %d 件" % n_partners)
    shown = sorted((e for e in plan if "diff_s" in e), key=lambda e: -e["diff_s"])
    for e in shown[:TIME_EXAMPLES]:
        a = by_id[e["id"]]
        print("  %s: %s → %s（差 %d 日）" % (a.get("originalFileName") or a["id"], timeutil.to_jst_str(library.current_instant(a)),
                                          timeutil.to_jst_str(timeutil.parse_aware(e["dateTimeOriginal"])), e["diff_s"] // 86400))
    if len(shown) > TIME_EXAMPLES:
        print("  ほか %d 件" % (len(shown) - TIME_EXAMPLES))


def _takeout_fix(argv, base_url):
    parser = argparse.ArgumentParser(prog="immich-api takeout fix", description="Takeout の .json で撮影日時と位置を直す（既定は表示だけ）")
    parser.add_argument("--index", metavar="FILE", help="索引ファイル（既定: 状態ディレクトリの takeout-index.jsonl）")
    parser.add_argument("--min-diff", default="24h", metavar="期間", help="これ以上ずれた撮影日時だけ直す（既定 24h）")
    parser.add_argument("--no-dates", action="store_true", help="撮影日時を直さない")
    parser.add_argument("--no-geo", action="store_true", help="位置を入れない")
    parser.add_argument("--json", action="store_true", help="計画を JSON で出す")
    parser.add_argument("--apply", action="store_true", help="実際に書く")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return EXIT_OK if e.code in (0, None) else EXIT_USAGE
    if args.no_dates and args.no_geo:
        return _usage_error("--no-dates と --no-geo を両方指定すると何も直せません")
    try:
        min_diff = timeutil.parse_duration(args.min_diff)
    except ValueError as e:
        return _usage_error(str(e))
    try:
        index = takeout.load_index(args.index)
    except (OSError, ValueError, KeyError) as e:
        print("immich-api: 索引を読めません: %s" % e, file=sys.stderr)
        return EXIT_ERROR
    if index is None:
        print("immich-api: 索引がありません。先に `immich-api takeout index` を実行してください", file=sys.stderr)
        return EXIT_ERROR

    def work(c):
        assets = library.search_all(c, {})
        plan = takeout.fix_plan(assets, index, min_diff, not args.no_dates, not args.no_geo)
        by_id = {a["id"]: a for a in assets}
        dated = [by_id[e["id"]] for e in plan if "dateTimeOriginal" in e]
        # 日時を変える資産がスタックに入っているかを確かめる。分からないまま書くと、スタックの一部だけ日時が動く。
        _report_stack_failures(library.fill_stacks(c, dated))
        unknown = [a["id"] for a in dated if "stack" not in a]
        if unknown:
            print("immich-api: %s" % library.StackUnknown(unknown), file=sys.stderr)
            return EXIT_ERROR
        movers = [a["id"] for a in dated if (a.get("stack") or {}).get("id")]
        members = {}  # スタック id → 仲間を含む資産 id（GET /stacks は読むだけ）
        partners = {}
        for aid in movers:
            sid = by_id[aid]["stack"]["id"]
            if sid not in members:
                members[sid] = [m["id"] for m in (c.request("GET", "/stacks/%s" % sid) or {}).get("assets") or []]
            partners[aid] = [m for m in members[sid] if m != aid]
        partner_dates = takeout.partner_dates(plan, partners)
        n_partners = len(partner_dates)
        if args.json:
            out = {"plan": plan, "partners": [dict({"id": pid}, **p) for pid, p in partner_dates.items()]}
            print(json.dumps(out, ensure_ascii=False, indent=2))
        if not args.apply:
            if not args.json:
                _print_fix_plan(plan, by_id, n_partners)
            return EXIT_OK
        # --json の標準出力は JSON だけに保つ
        log = sys.stderr if args.json else sys.stdout
        if n_partners:
            print("スタックの仲間も日時を合わせる: %d 件" % n_partners, file=log)
        ok, bad = takeout.apply_fix(c, plan, partners)
        print("書きました: %d 件（失敗 %d 件）" % (ok, bad), file=log)
        return EXIT_ERROR if bad else EXIT_OK

    return _run_with_client(base_url, work)


def _takeout(argv):
    """takeout サブコマンド。index は NAS へ ssh するだけでログイン不要、fix は Immich を使う。"""
    if not argv or argv[0] not in ("index", "fix"):
        return _usage_error("使い方: immich-api takeout index [--host HOST] [--src DIR] | takeout fix [--apply]")
    if argv[0] == "index":
        return _takeout_index(argv[1:])
    base_url = _base_url()
    if base_url is None:
        return EXIT_USAGE
    return _takeout_fix(argv[1:], base_url)


def main(argv):
    if argv and argv[0] == "takeout":
        return _takeout(argv[1:])
    if argv and argv[0] in COMMANDS:
        base_url = _base_url()
        if base_url is None:
            return EXIT_USAGE
        try:
            return COMMANDS[argv[0]](argv[1:], base_url)
        except SystemExit as e:
            return EXIT_OK if e.code in (0, None) else EXIT_USAGE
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
