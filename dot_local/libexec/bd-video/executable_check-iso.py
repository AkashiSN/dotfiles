#!/usr/bin/env python3
"""BD ビデオの ISO を、家庭用プレーヤーと同じ見方で確かめる。

作ったプログラム（tsMuxeR）の報告にも OS のマウントにも頼らず、ISO を先頭から番地をたどって読む。
パソコンの再生ソフトは多少の誤りがあっても再生できてしまうので、再生できることは根拠にしない。

終了コード: 0 = 合格、1 = 不合格（焼かない）、2 = 使い方の誤り
"""

import argparse
import os
import sys

# -I はスクリプトのディレクトリを sys.path に入れないので、自分で足す。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bdmv  # noqa: E402
import udf  # noqa: E402

EXIT_OK, EXIT_NG, EXIT_USAGE = 0, 1, 2


def positive(text):
    if not (text.isascii() and text.isdigit() and int(text) > 0):
        raise argparse.ArgumentTypeError(f"1 以上の整数にしてください（{text}）")
    return int(text)


def main():
    parser = argparse.ArgumentParser(prog="check-iso.py", description="BD ビデオの ISO を検査する")
    parser.add_argument("iso", metavar="ISO")
    parser.add_argument("--chapters", type=positive, metavar="N", help="あるはずのチャプターの数")
    args = parser.parse_args()

    failed = 0

    def report(ok, msg):
        nonlocal failed
        failed += not ok
        # ISO から読んだ名前に改行があっても 1 行にする
        print(("OK   " if ok else "NG   ") + " ".join(msg.splitlines()))
        return bool(ok)

    try:
        f = open(args.iso, "rb")
    except OSError as e:
        print(f"check-iso.py: {args.iso} を開けません（{e.strerror}）", file=sys.stderr)
        return EXIT_USAGE
    with f:
        volume = udf.check(f, f.seek(0, os.SEEK_END), report)
        if volume:
            bdmv.check(volume, report, args.chapters)

    if failed:
        print(f"結果: 不合格（NG が {failed} 件）。家庭用プレーヤーでは再生できないおそれがある")
        return EXIT_NG
    print("結果: 合格")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
