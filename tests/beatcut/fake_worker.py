"""テスト用の偽の作業プロセス。最初の引数で振る舞いを選ぶ.

stages <log> <root> [引数...]  ログに開始と終了を書き、その間に段階を 2 つ出して終わる
sixstems <root>               <root>/analysis/stems/htdemucs_6s に htdemucs の分離音を写し、guitar と piano を無音で足して終わる
fail                          標準エラーへ 30 行書いて、終了コード 3 で終わる
flood                         標準エラーへ約 1 MB 書いて終わる
progress                      標準エラーへ \r で上書きする進み具合を 1 行書いて、終了コード 3 で終わる
gate <gate> <stage>           段階を 1 つ出し、<gate> のファイルができるまで待って終わる
hang <pidfile>                孫の sleep 60 を起こし、その PID を <pidfile> に書いて待つ
orphan <pidfile>              孫の sleep 60 を起こし、その PID を <pidfile> に書いて、待たずに終わる
stubborn <pidfile>            SIGTERM を無視し、自分の PID を <pidfile> に書いて待つ
"""
import json
import os
import signal
import subprocess
import sys
import time

mode, args = sys.argv[1], sys.argv[2:]


def stage(key):
    print(json.dumps({"stage": key}), flush=True)


if mode == "stages":
    log, root = args[0], args[1]
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"start": root, "argv": args[1:]}, ensure_ascii=False) + "\n")
    print("JSON ではない行", flush=True)
    print("[1, 2]", flush=True)
    for key in ("stems", "vocals"):
        stage(key)
        time.sleep(0.05)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"end": root}, ensure_ascii=False) + "\n")
elif mode == "sixstems":
    import shutil

    import soundfile as sf

    src = os.path.join(args[0], "analysis", "stems", "htdemucs")
    dst = os.path.join(args[0], "analysis", "stems", "htdemucs_6s")
    os.makedirs(dst, exist_ok=True)
    for name in os.listdir(src):
        shutil.copy(os.path.join(src, name), os.path.join(dst, name))
    for name in ("guitar", "piano"):
        data, sr = sf.read(os.path.join(src, "other.flac"))
        sf.write(os.path.join(dst, f"{name}.flac"), data * 0, sr, subtype="PCM_16")
    stage("stems")
elif mode == "fail":
    for i in range(30):
        print(f"行 {i}", file=sys.stderr)
    sys.exit(3)
elif mode == "flood":
    for i in range(25000):
        sys.stderr.write("x" * 40 + "\n")
elif mode == "progress":
    for pct in (0, 50, 100):
        sys.stderr.write(f"\r読み込み {pct}%")
        sys.stderr.flush()
        time.sleep(0.05)
    sys.stderr.write("\n")
    sys.exit(3)
elif mode == "gate":
    stage(args[1])
    while not os.path.exists(args[0]):
        time.sleep(0.02)
elif mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open(args[0] + ".tmp", "w") as f:
        f.write(str(os.getpid()))
    os.replace(args[0] + ".tmp", args[0])
    time.sleep(60)
elif mode == "orphan":
    child = subprocess.Popen(["sleep", "60"])
    with open(args[0] + ".tmp", "w") as f:
        f.write(str(child.pid))
    os.replace(args[0] + ".tmp", args[0])
elif mode == "hang":
    child = subprocess.Popen(["sleep", "60"])
    with open(args[0] + ".tmp", "w") as f:
        f.write(str(child.pid))
    os.replace(args[0] + ".tmp", args[0])
    stage("stems")
    child.wait()
